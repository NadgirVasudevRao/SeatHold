# SeatHold

SeatHold is a FastAPI backend for temporarily reserving event seats. It uses SQLite transactions to handle competing requests and an idempotency key to make reservation creation safe to retry.

## Run locally

Use Python 3.11. From the repository root, run the commands for your shell.

**Windows PowerShell**

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn seathold.main:app --port 8080
```

**Linux, macOS or WSL**

```sh
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn seathold.main:app --port 8080
```

Open [Swagger UI](http://127.0.0.1:8080/api/docs). A fresh database starts with 80 seats and no reservations for a sample event. The default file is `data/seathold.db`. Set `SEATHOLD_DB_PATH` to choose another file.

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

Stop the development server with Ctrl+C or open another terminal. Use Linux, macOS or WSL with the virtual environment activated. The test harness passes a listening socket to a child process using POSIX file descriptors, so it does not run in native Windows PowerShell. In WSL, create a separate Linux virtual environment rather than reusing the Windows one.

```sh
python -m unittest discover -s tests -v
python scripts/load_reservations.py --buyers 100 --rounds 5
```

Both commands start local HTTP servers with temporary databases. The tests check state transitions, expiry, multi-seat requests, and competing buyers. The load script compares distinct buyers with same-key retries and checks the stored reservations. For 100 distinct buyers competing for one seat, one success and 99 conflicts is the expected result.

## Performance benchmarks

The [SQLite baseline for v1.0.0](benchmarks/README.md) covers 2,700 requests across 55 local HTTP bursts. In each 100-client race for one seat, one buyer got the hold and the other 99 received HTTP 409. With a shared idempotency key, all 100 requests returned the same reservation.

For 50 clients booking different seats, median burst throughput was 213 requests/s and p95 latency was 207 ms. These are short bursts on a single worker, not sustained production capacity. See the [raw results](benchmarks/sqlite-v1.0.0.json) and [benchmark runner](benchmarks/run.py).

## Design and limits

- `seathold/main.py` starts a `BEGIN IMMEDIATE` transaction before checking availability. The reservation, seat updates and history links commit together. SQLite permits only one writer at a time; contention can exceed the lock timeout.
- `seathold/database.py` creates the schema and releases expired holds during booking and availability requests. There is no background worker. Even availability checks take a write lock. Event dates are illustrative, not enforced.
- `seathold/schemas.py` defines Pydantic models. The creation key may also be supplied in the body as `idempotency_key`; the header takes precedence. Keys are global. Reusing one with a different valid payload returns the existing reservation in its current state rather than rejecting the mismatch.
- This demo has no authentication, ownership checks or payment processing. Use sample data only.
