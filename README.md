# Dziennik treningowy

Projekt z przedmiotu Metody wirtualizacji. Projekt wykonują Kacper Noweta i Aleksander Ostrycharz.

## Uruchomienie

Do uruchomienia projektu potrzebny jest działający Docker z Docker Compose. Uruchom poniższe polecenie w katalogu repozytorium:

```sh
docker compose up --build -d
```

Aby uruchomić projekt z kilkoma instancjami backendu (skalowanie), dodaj parametr `--scale`:

```sh
docker compose up --build -d --scale backend=3
```

Po uruchomieniu dostępne są następujące usługi:

- **Frontend Streamlit:** [localhost:8501](http://localhost:8501)
- **API FastAPI (przez Nginx):** [localhost:8000](http://localhost:8000) — dokumentacja Swagger pod [localhost:8000/docs](http://localhost:8000/docs)
- **Prometheus:** [localhost:9090](http://localhost:9090)
- **Grafana:** [localhost:3000](http://localhost:3000) (domyślne logowanie: `admin` / `admin`, gotowy dashboard *Dziennik Treningowy - Monitoring*)

Compose ma domyślne ustawienia do uruchomienia lokalnego. Opcjonalny plik `.env` może je nadpisać. Wzór ustawień jest w `.env.example`.

| Zmienna | Domyślna wartość | Znaczenie |
| --- | --- | --- |
| `POSTGRES_DB` | `baza` | Nazwa bazy danych |
| `POSTGRES_USER` | `uzytkownik` | Użytkownik bazy |
| `POSTGRES_PASSWORD` | `haslo` | Hasło użytkownika bazy |
| `DB_HOST` | `baza` | Adres bazy z perspektywy backendu |
| `REDIS_HOST` | `redis` | Adres serwera Redis z perspektywy backendu |
| `BACKEND_URL` | `http://nginx:8000` | Adres API z perspektywy frontendu |
| `ALERT_PROG_OPERACJI` | `3` | Liczba operacji jednego autora w ciągu 60 s wywołująca alert |
| `GRAFANA_USER` | `admin` | Nazwa użytkownika administratora w Grafanie |
| `GRAFANA_PASSWORD` | `admin` | Hasło administratora w Grafanie |

Polecenie `docker compose down` zatrzymuje i usuwa kontenery, zachowując dane w nazwanym wolumenie.

## Architektura

- **Frontend** działa w osobnym obrazie Streamlit i korzysta z API przez reverse proxy Nginx. W widoku **Treningi** pokazuje szczegóły treningu z powiązanymi ćwiczeniami oraz umożliwia edycję i archiwizację. Pozostałe widoki służą do dodawania treningów, przeglądania historii, podglądu wykrytych **Alertów** i sprawdzania stanu połączenia (wraz z ID instancji backendu, która obsłużyła zapytanie).
- **Nginx** pełni rolę reverse proxy wystawiającego port `8000` i rozdzielającego ruch pomiędzy działające repliki backendu (przy użyciu wbudowanego DNS Dockera).
- **Backend** (FastAPI) jest bezstanowy — cały stan utrzymują PostgreSQL i Redis. Udostępnia API JSON oraz endpoint `/metrics` dla Prometheusa. Przy starcie wykonuje migrację `backend/sql/historia_treningow.sql` z użyciem blokady doradczej PostgreSQL (`pg_advisory_xact_lock`), aby równolegle uruchamiane repliki nie kolidowały ze sobą.
- **Redis** (`redis:7-alpine`) przechowuje cache dla zapytań `GET /treningi` i `GET /treningi/{id}` (TTL 60 s). Każda modyfikacja (`POST`, `PUT`, `DELETE`) automatycznie unieważnia odpowiednie klucze cache.
- **PostgreSQL** (`postgres:16-alpine`) korzysta z wolumenu `wolumen_bazy`. Skrypt `backend/sql/create_treningi.sql` tworzy tabele `treningi` i `cwiczenia` wraz z danymi startowymi przy pierwszym uruchomieniu wolumenu, a `backend/sql/historia_treningow.sql` dodaje kolumnę archiwizacji oraz tabele `historia_treningow` i `alerty`.
- **Prometheus i Grafana** zbierają co 5 s metryki z `/metrics` wszystkich działających instancji backendu (wykrywanie przez `dns_sd_configs` dla nazwy `backend`) i wizualizują je na automatycznie skonfigurowanym dashboardzie (ruch HTTP na instancję, średnia latencja API, trafienia/pudła cache Redis oraz liczba alertów).

## Moduły bonusowe

W projekcie zaimplementowano 4 moduły bonusowe:

1. **Cache (Redis):** buforowanie list i szczegółów treningów z unieważnianiem po zmianach oraz zliczaniem trafień/pudeł (`dziennik_cache_total`).
2. **Prometheus + Grafana:** endpoint `/metrics` na backendzie, automatyczne zbieranie metryk ze wszystkich replik oraz gotowy dashboard w Grafanie z 4 panelami.
3. **Alerty / detekcja anomalii:** reguła progowa sprawdzająca strumień zdarzeń w `historia_treningow` — wykonanie co najmniej 3 operacji przez tego samego autora w ciągu 60 sekund zapisuje wpis w tabeli `alerty` (dostępny przez `GET /alerty` i w zakładce **Alerty** w Streamlit) oraz inkrementuje metrykę `dziennik_alerty_total`.
4. **Skalowanie:** bezstanowy backend uruchamiany z `--scale backend=N` za serwerem Nginx. Do weryfikacji rozkładu obciążenia służy skrypt `skrypt_obciazenia.py`:
   ```sh
   python skrypt_obciazenia.py
   ```
   Skrypt wysyła równolegle 240 zapytań do `http://localhost:8000` i wypisuje liczbę obsłużonych żądań dla każdej instancji backendu.

## Historia zmian

Przed dodaniem, edycją lub archiwizacją wpisz **Autora zmian** w menu bocznym. Autor jest deklarowany przez użytkownika. Backend zapisuje zmianę treningu oraz wpis historii w jednej transakcji. Trening po usunięciu trafia do archiwum. Jego historię można odczytać w widoku **Historia zmian**, wybierając **Archiwum**.

Historia zawiera operację, autora, czas nadany przez bazę oraz dane przed zmianą i po niej. Zbieranie historii zaczyna się od pierwszej operacji wykonanej przez API po wdrożeniu tej funkcji. Dlatego dane startowe i starsze treningi mogą mieć pustą historię.

## API i format JSON

Żądania z danymi oraz odpowiedzi używają `Content-Type: application/json`. Daty treningów mają format `RRRR-MM-DD`, a czasy wpisów historii są w formacie ISO 8601 ze strefą czasową.

| Metoda | Ścieżka | Zastosowanie | Kody odpowiedzi |
| --- | --- | --- | --- |
| GET | `/` | Informacja o działaniu API oraz ID instancji backendu | 200 |
| GET | `/health` | Gotowość backendu i połączenia z bazą | 200, 503 |
| GET | `/metrics` | Metryki aplikacji w formacie Prometheusa | 200 |
| GET | `/alerty` | Lista do 50 ostatnich alertów progowych (od najnowszego) | 200 |
| GET | `/treningi` | Lista aktywnych treningów. Parametr `archiwalne=true` zwraca treningi w archiwum | 200, 400 |
| GET | `/treningi/{id}` | Jeden aktywny trening z listą ćwiczeń | 200, 400, 404 |
| POST | `/treningi` | Dodanie treningu i wpisu historii | 201, 400 |
| PUT | `/treningi/{id}` | Zmiana danych aktywnego treningu i zapis historii | 200, 400, 404 |
| DELETE | `/treningi/{id}` | Archiwizacja aktywnego treningu i zapis historii | 200, 400, 404 |
| GET | `/treningi/{id}/history` | Historia treningu, również zarchiwizowanego, od najnowszego wpisu | 200, 400, 404 |

Przykładowe żądanie `POST` lub `PUT`. Pola `nazwa` i `autor` muszą zawierać tekst, a `autor` mieści do 100 znaków.

```json
{
  "data": "2026-11-08",
  "nazwa": "Trening klatki i ramion",
  "autor": "Łukasz"
}
```

Każda pozycja listy oraz odpowiedzi na `POST` i `PUT` mają pola `id`, `data` i `nazwa`. Szczegóły treningu zawierają dodatkowo tablicę `cwiczenia`. Poniżej znajduje się przykładowa odpowiedź z `GET /treningi/1`.

```json
{
  "id": 1,
  "data": "2026-11-01",
  "nazwa": "Góra ciała - Siła",
  "cwiczenia": [
    {
      "id": 1,
      "nazwa_cwiczenia": "Wyciskanie na maszynie",
      "serie": 4,
      "powtorzenia": 10,
      "ciezar_kg": 45
    },
    {
      "id": 2,
      "nazwa_cwiczenia": "Rozpiętki Butterfly",
      "serie": 3,
      "powtorzenia": 12,
      "ciezar_kg": 50
    }
  ]
}
```

Żądanie `DELETE` przyjmuje JSON `{"autor": "Łukasz"}`. Po archiwizacji zwraca np. `{"komunikat": "Trening został usunięty", "id": 1}`.

Poniżej znajduje się przykładowa odpowiedź z `GET /treningi/1/history`.

```json
[
  {
    "id": 1,
    "operacja": "usuniecie",
    "autor": "Łukasz",
    "czas": "2026-11-20T13:42:00+00:00",
    "przed": {"data": "2026-11-01", "nazwa": "Góra ciała - Siła"},
    "po": null
  }
]
```

Pole `operacja` ma jedną z wartości `dodanie`, `edycja`, `usuniecie`. Przy dodaniu `przed` ma wartość `null`, a przy usunięciu `po` ma wartość `null`.

Kod `400` oznacza błędne dane, np. pustą nazwę, brak autora lub nieprawidłowe ID. Odpowiedź zawiera tablicę błędów w polu `detail`. Kod `404` zwraca `{"detail": "Nie znaleziono treningu"}`, gdy zasób nie istnieje lub jest w archiwum, a żądanie dotyczy wyłącznie aktywnych treningów. `GET /health` zwraca przy powodzeniu `{"status_backendu": "ok", "status_bazy": "ok"}`, a w razie braku połączenia z bazą kod `503` i opis w polu `detail`.

## Testy

```sh
docker compose -f docker-compose.test.yml up --build --abort-on-container-exit --exit-code-from testy
```

Pytest sprawdza endpointy i błędy walidacji, powiązanie treningów z ćwiczeniami, historię dodania, edycji i archiwizacji, a także endpoint `/metrics` i wyzwalanie alertów progowych (`/alerty`). Testy korzystają z osobnej, tymczasowej bazy PostgreSQL. Po zakończeniu można posprzątać środowisko poleceniem `docker compose -f docker-compose.test.yml down`.

## AI

W projekcie wspomagano się narzędziami AI (m.in. Codex / Antigravity) przy bardziej złożonych zagadnieniach technicznych oraz w sytuacjach problematycznych podczas konfiguracji środowiska i debugowania. W szczególności AI wykorzystano do:

KM3 (historia i testy): przeglądu istniejącego kodu, implementacji mechanizmu historii zmian i soft-delete, przygotowania automatycznych testów integracyjnych (pytest + tmpfs) oraz aktualizacji dokumentacji.
Skalowania i synchronizacji: konfiguracji dynamicznego load balancingu w Nginx (resolver 127.0.0.11 i zmienna upstreamu), synchronizacji równoległych migracji bazy danych za pomocą blokady doradczej pg_advisory_xact_lock oraz napisania skryptu obciążeniowego (skrypt_obciazenia.py).
Cache i monitoringu: integracji warstwy cache w Redisie (wraz z unieważnianiem kluczy i bezpiecznym fallbackiem), przygotowania metryk i wykrywania usług w Prometheusie (dns_sd_configs), dashboardów Grafany oraz implementacji reguły alertów progowych.
Rozwiązywania problemów: diagnozowania błędów sieciowych między kontenerami w Docker Compose, problemów z walidacją i konfiguracją testów.
