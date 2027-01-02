# SeatHold

SeatHold is a FastAPI backend for temporarily reserving event seats. It uses PostgreSQL row locks to handle competing requests and an idempotency key to make reservation creation safe to retry.

## Run locally

Use Python 3.11 and a running PostgreSQL server (tested on 16). Create two empty databases named `seathold` and `seathold_test` with your local PostgreSQL role as owner. Using pgAdmin, choose **Databases → Create → Database** twice, or use `createdb seathold` and `createdb seathold_test` if your role can create databases. The application creates tables on startup. It does not read or convert SQLite files; keep any v1 data separately.

The examples use PostgreSQL's local connection defaults. If needed, set `PGHOST`, `PGPORT` and `PGUSER` to match your installation and use PostgreSQL's password file (`pgpass.conf` on Windows or `.pgpass` on Linux). Keep credentials out of source control. Run these commands from the repository root.

**Windows PowerShell**

```powershell
$env:SEATHOLD_DSN = 'dbname=seathold'
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn seathold.main:app --port 8080
```

**Linux, macOS or WSL**

```sh
export SEATHOLD_DSN='dbname=seathold'
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn seathold.main:app --port 8080
```

Open [Swagger UI](http://127.0.0.1:8080/api/docs). A fresh database starts with 80 seats and no reservations for a sample event. Use a dedicated database: `SEATHOLD_DSN` is required.

## Try a reservation

1. Call `GET /api/events` and then `GET /api/events/seathold-demo`. Pick an available seat.
2. Call `POST /api/events/seathold-demo/reservations` with the header `Idempotency-Key: example-hold-001` and the JSON below. Substitute your seat if needed.

```json
{"customer_name": "Demo Buyer", "seat_codes": ["A1"], "hold_minutes": 10}
```

3. Repeat the request with the same key. Both responses return `201`, but the retry returns `replayed: true` with the same reservation ID and expiry. A fresh key for the same held seat returns `409`.
4. Use `GET /api/reservations/{id}` to check the hold. While it is pending, use `POST /api/reservations/{id}/confirm` to sell the seat or `POST /api/reservations/{id}/cancel` to release it. A second transition returns `409`.

Alternatively, import the [Postman collection](postman/SeatHold.postman_collection.json) and run it in order against a disposable database. Each run leaves one seat sold.

## Tests and load checks

Stop the development server with Ctrl+C or use another terminal. Use a Python 3.11 virtual environment and a dedicated PostgreSQL test database whose name ends in _test. The harness creates a random schema for each server run and drops that schema on teardown. It keeps POSIX socket handoff on Linux/macOS and starts Uvicorn on an ephemeral localhost port on Windows.

**Windows PowerShell** (run from the repository root with the project virtual environment active):

```powershell
$env:PGHOST = '127.0.0.1'
$env:PGPORT = '5432'
$env:PGUSER = 'postgres'
$env:PGPASSFILE = "$env:APPDATA\postgresql\pgpass.conf"
$env:SEATHOLD_TEST_DSN = 'dbname=seathold_test'
python -m unittest discover -s tests -v
python scripts/load_reservations.py --buyers 100 --rounds 5
```

**Linux, macOS or WSL:**

```sh
export SEATHOLD_TEST_DSN='dbname=seathold_test'
python -m unittest discover -s tests -v
python scripts/load_reservations.py --buyers 100 --rounds 5
```

Tests cover state transitions, atomic multi-seat allocation, expired holds, same-key retries and races between conflicting operations.
## Design and limits

- `seathold/main.py` claims a globally unique idempotency key with `INSERT ... ON CONFLICT DO NOTHING`. A competing insert waits for the winner; a subsequent query under PostgreSQL's default Read Committed isolation retrieves the committed hold. Reusing a key with a different valid payload still replays the current state, as in v1. The header takes precedence over the JSON key.
- For a new key, the transaction locks requested seats in ascending ID order with `SELECT ... FOR UPDATE`. It checks all seats before allocating them. If any are unavailable, the transaction rolls back, including the key claim. Confirm and cancel lock the reservation row and recheck its deadline before changing state.
- `seathold/database.py` expires due holds and releases seats in one atomic SQL statement before each booking or availability transaction. Cleanup can now persist even when the subsequent request fails. There is no background scheduler. Partial indexes cover pending expiry times and current seat owners.
- The default connection pool uses 4–10 connections per process. Set `SEATHOLD_POOL=0` for the on-demand connection control. Use the [comparison report](benchmarks/postgres.md) for results, reproduction steps and limitations. The [SQLite report](benchmarks/README.md) documents v1 only.
- This is a local demo, not a production ticketing service. Event dates are illustrative. There are no accounts, ownership checks or payments. Use sample data only. Lock waits and pool exhaustion can still cause request failures.
