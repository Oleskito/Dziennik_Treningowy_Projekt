import json
import logging
import os
import socket
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Annotated

import psycopg
import redis
from fastapi import FastAPI, HTTPException, Path as PathParam, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from prometheus_client import Counter
from prometheus_fastapi_instrumentator import Instrumentator
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, StringConstraints

logger = logging.getLogger("uvicorn.error")

IdTreningu = Annotated[int, PathParam(ge=1, le=2_147_483_647)]
MIGRACJA_HISTORII = Path(__file__).resolve().parents[1] / "sql" / "historia_treningow.sql"
CACHE_TTL_SEKUND = 60
ALERT_PROG_OPERACJI = int(os.getenv("ALERT_PROG_OPERACJI", "3"))

LICZNIK_CACHE = Counter(
    "dziennik_cache_total",
    "Liczba trafień i pudeł w cache Redis",
    ["wynik"],
)
LICZNIK_ALERTOW = Counter(
    "dziennik_alerty_total",
    "Liczba alertów wygenerowanych przez regułę progową",
)


class ZmianaTreningu(BaseModel):
    autor: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100, pattern=r"^[^\x00]+$")]


class DaneTreningu(ZmianaTreningu):
    data: date
    nazwa: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, pattern=r"^[^\x00]+$")]


def polacz_z_baza():
    return psycopg.connect(
        host=os.getenv("DB_HOST"),
        dbname=os.getenv("POSTGRES_DB"),
        user=os.getenv("POSTGRES_USER"),
        password=os.getenv("POSTGRES_PASSWORD"),
        port=os.getenv("DB_PORT", "5432"),
        row_factory=dict_row,
    )


def polacz_z_redis():
    host = os.getenv("REDIS_HOST")
    if not host:
        return None
    return redis.Redis(
        host=host,
        port=int(os.getenv("REDIS_PORT", "6379")),
        decode_responses=True,
        socket_connect_timeout=1,
        socket_timeout=1,
    )


def pobierz_z_cache(klucz: str):
    klient = polacz_z_redis()
    if klient is None:
        return None
    try:
        wartosc = klient.get(klucz)
    except redis.RedisError as blad:
        logger.warning("Błąd odczytu Redis (%s): %s", klucz, blad)
        return None

    if wartosc is not None:
        LICZNIK_CACHE.labels(wynik="hit").inc()
        logger.info("CACHE HIT [%s] na instancji %s", klucz, socket.gethostname())
        return json.loads(wartosc)

    LICZNIK_CACHE.labels(wynik="miss").inc()
    logger.info("CACHE MISS [%s] na instancji %s", klucz, socket.gethostname())
    return None


def zapisz_w_cache(klucz: str, dane):
    klient = polacz_z_redis()
    if klient is None:
        return
    try:
        klient.setex(klucz, CACHE_TTL_SEKUND, json.dumps(jsonable_encoder(dane)))
    except redis.RedisError as blad:
        logger.warning("Błąd zapisu Redis (%s): %s", klucz, blad)


def wyczysc_cache(*klucze: str):
    klient = polacz_z_redis()
    if klient is None or not klucze:
        return
    try:
        klient.delete(*klucze)
    except redis.RedisError as blad:
        logger.warning("Błąd czyszczenia Redis: %s", blad)


@asynccontextmanager
async def cykl_zycia_aplikacji(_app: FastAPI):
    with polacz_z_baza() as polaczenie:
        polaczenie.execute("SELECT pg_advisory_xact_lock(12345)")
        polaczenie.execute(MIGRACJA_HISTORII.read_text(encoding="utf-8"))
    yield


app = FastAPI(title="Dziennik Treningowy API", lifespan=cykl_zycia_aplikacji)
Instrumentator().instrument(app).expose(app, endpoint="/metrics")


@app.exception_handler(RequestValidationError)
async def obsluz_blad_walidacji(zapytanie: Request, blad: RequestValidationError):
    odpowiedz = await request_validation_exception_handler(zapytanie, blad)
    odpowiedz.status_code = 400
    return odpowiedz


def pobierz_trening_do_zmiany(polaczenie, id_treningu):
    trening = polaczenie.execute(
        """
        SELECT id, data, nazwa FROM treningi
        WHERE id = %s AND usunieto_o IS NULL FOR UPDATE
        """,
        (id_treningu,),
    ).fetchone()
    if trening is None:
        raise HTTPException(status_code=404, detail="Nie znaleziono treningu")
    return trening


def dane_json(trening):
    if trening is None:
        return None
    return Jsonb({"data": trening["data"].isoformat(), "nazwa": trening["nazwa"]})


def zapisz_historie(polaczenie, id_treningu, operacja, autor, *, przed=None, po=None):
    polaczenie.execute(
        """
        INSERT INTO historia_treningow (trening_id, operacja, autor, przed, po)
        VALUES (%s, %s, %s, %s, %s)
        """,
        (id_treningu, operacja, autor, dane_json(przed), dane_json(po)),
    )
    sprawdz_regule_alertu(polaczenie, autor)


def sprawdz_regule_alertu(polaczenie, autor: str):
    wynik = polaczenie.execute(
        """
        SELECT COUNT(*) AS liczba
        FROM historia_treningow
        WHERE autor = %s AND czas >= clock_timestamp() - INTERVAL '60 seconds'
        """,
        (autor,),
    ).fetchone()
    liczba = wynik["liczba"]
    if liczba >= ALERT_PROG_OPERACJI:
        opis = f"Autor '{autor}' wykonał {liczba} operacje w ciągu ostatnich 60 sekund (próg: {ALERT_PROG_OPERACJI})."
        polaczenie.execute(
            """
            INSERT INTO alerty (autor, typ, opis, liczba_operacji)
            VALUES (%s, %s, %s, %s)
            """,
            (autor, "duzo_operacji", opis, liczba),
        )
        LICZNIK_ALERTOW.inc()
        logger.warning("ALERT PROGOWY: %s", opis)


@app.get("/")
def strona_glowna():
    return {
        "komunikat": "Dziennik Treningowy - Backend działa poprawnie!",
        "instancja": socket.gethostname(),
    }


@app.get("/health")
def status_systemu():
    try:
        with polacz_z_baza() as polaczenie:
            polaczenie.execute("SELECT 1")
        return {"status_backendu": "ok", "status_bazy": "ok"}
    except psycopg.Error as blad:
        raise HTTPException(status_code=503, detail="Brak połączenia z bazą") from blad


@app.get("/treningi")
def pobierz_treningi(archiwalne: bool = False):
    logger.info("GET /treningi obsłużone przez instancję %s", socket.gethostname())
    klucz_cache = f"treningi:{'archiwalne' if archiwalne else 'aktywne'}"
    z_cache = pobierz_z_cache(klucz_cache)
    if z_cache is not None:
        return z_cache

    with polacz_z_baza() as polaczenie:
        wynik = polaczenie.execute(
            """
            SELECT id, data, nazwa FROM treningi
            WHERE (usunieto_o IS NOT NULL) = %s ORDER BY id
            """,
            (archiwalne,),
        ).fetchall()
        zapisz_w_cache(klucz_cache, wynik)
        return wynik


@app.get("/treningi/{id_treningu}")
def pobierz_trening(id_treningu: IdTreningu):
    klucz_cache = f"trening:{id_treningu}"
    z_cache = pobierz_z_cache(klucz_cache)
    if z_cache is not None:
        return z_cache

    with polacz_z_baza() as polaczenie:
        trening = polaczenie.execute(
            "SELECT id, data, nazwa FROM treningi WHERE id = %s AND usunieto_o IS NULL",
            (id_treningu,),
        ).fetchone()
        if trening is None:
            raise HTTPException(status_code=404, detail="Nie znaleziono treningu")

        trening["cwiczenia"] = polaczenie.execute(
            """
            SELECT id, nazwa_cwiczenia, serie, powtorzenia, ciezar_kg
            FROM cwiczenia WHERE trening_id = %s ORDER BY id
            """,
            (id_treningu,),
        ).fetchall()
        zapisz_w_cache(klucz_cache, trening)
        return trening


@app.post("/treningi", status_code=201)
def dodaj_trening(trening: DaneTreningu):
    with polacz_z_baza() as polaczenie:
        nowy = polaczenie.execute(
            "INSERT INTO treningi (data, nazwa) VALUES (%s, %s) RETURNING id, data, nazwa",
            (trening.data, trening.nazwa),
        ).fetchone()
        zapisz_historie(polaczenie, nowy["id"], "dodanie", trening.autor, po=nowy)
    wyczysc_cache("treningi:aktywne", "treningi:archiwalne")
    return nowy


@app.put("/treningi/{id_treningu}")
def edytuj_trening(id_treningu: IdTreningu, trening: DaneTreningu):
    with polacz_z_baza() as polaczenie:
        poprzedni = pobierz_trening_do_zmiany(polaczenie, id_treningu)
        zmieniony = polaczenie.execute(
            "UPDATE treningi SET data = %s, nazwa = %s WHERE id = %s RETURNING id, data, nazwa",
            (trening.data, trening.nazwa, id_treningu),
        ).fetchone()
        zapisz_historie(
            polaczenie, id_treningu, "edycja", trening.autor, przed=poprzedni, po=zmieniony
        )
    wyczysc_cache("treningi:aktywne", "treningi:archiwalne", f"trening:{id_treningu}")
    return zmieniony


@app.delete("/treningi/{id_treningu}")
def usun_trening(id_treningu: IdTreningu, zmiana: ZmianaTreningu):
    with polacz_z_baza() as polaczenie:
        trening = pobierz_trening_do_zmiany(polaczenie, id_treningu)
        polaczenie.execute(
            "UPDATE treningi SET usunieto_o = clock_timestamp() WHERE id = %s",
            (id_treningu,),
        )
        zapisz_historie(polaczenie, id_treningu, "usuniecie", zmiana.autor, przed=trening)
    wyczysc_cache("treningi:aktywne", "treningi:archiwalne", f"trening:{id_treningu}")
    return {"komunikat": "Trening został usunięty", "id": id_treningu}


@app.get("/alerty")
def pobierz_alerty():
    with polacz_z_baza() as polaczenie:
        return polaczenie.execute(
            """
            SELECT id, autor, typ, opis, liczba_operacji, utworzono_o
            FROM alerty
            ORDER BY id DESC
            LIMIT 50
            """
        ).fetchall()


@app.get("/treningi/{id_treningu}/history")
def pobierz_historie(id_treningu: IdTreningu):
    with polacz_z_baza() as polaczenie:
        istnieje = polaczenie.execute("SELECT 1 FROM treningi WHERE id = %s", (id_treningu,))
        if istnieje.fetchone() is None:
            raise HTTPException(status_code=404, detail="Nie znaleziono treningu")

        return polaczenie.execute(
            """
            SELECT id, operacja, autor, czas, przed, po FROM historia_treningow
            WHERE trening_id = %s ORDER BY id DESC
            """,
            (id_treningu,),
        ).fetchall()
