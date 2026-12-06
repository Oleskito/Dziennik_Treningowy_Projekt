"""Prosty test obciążeniowy sprawdzający rozkład ruchu na instancje backendu."""

import json
import time
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

ADRES_API = "http://localhost:8000"
LICZBA_ZAPYTAN = 120
WATKI = 10


def wyslij_zapytanie(_):
    with urllib.request.urlopen(f"{ADRES_API}/", timeout=5) as odp:
        dane = json.loads(odp.read().decode("utf-8"))
    with urllib.request.urlopen(f"{ADRES_API}/treningi", timeout=5) as odp_lista:
        odp_lista.read()
    return dane.get("instancja", "nieznana")


if __name__ == "__main__":
    start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=WATKI) as pula:
        instancje = list(pula.map(wyslij_zapytanie, range(LICZBA_ZAPYTAN)))
    czas = time.perf_counter() - start

    rozklad = Counter(instancje)
    print(f"Wysłano {LICZBA_ZAPYTAN * 2} zapytań HTTP w {czas:.2f} s")
    print("Rozkład zapytań na instancje backendu:")
    for instancja, ile in rozklad.items():
        print(f"  - {instancja}: {ile} razy")
