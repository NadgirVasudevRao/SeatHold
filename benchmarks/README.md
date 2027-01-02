# SeatHold · SQLite baseline

[Version 1.0.0](https://github.com/NadgirVasudevRao/SeatHold/commit/a3b138797055d55b95273f2a5710ced6688bc565) · 25 December 2026 · Local HTTP, single Uvicorn worker

All 12 regression tests passed before the benchmark. All 55 measured bursts passed the correctness checks. Across 2,700 measured requests there were 800 availability responses, 330 new holds, 785 creation replays and 785 expected conflicts. No unexpected responses or duplicate allocations were observed. This is not a sustained throughput test.

## Measurements

Requests/s is the median of five burst rates, with the slowest and fastest rate shown. Latency columns are milliseconds, pooled across all five bursts per row, using nearest rank. Percentiles at low sample counts, particularly p99, are noisy. The competing row combines successes and conflicts; it does not measure successful booking speed.

|Scenario|Clients|Requests|Requests/s (range)|p50|p95|p99|
|---|---:|---:|---:|---:|---:|---:|
|availability|10|50|487.0 (130.6–563.9)|16.9|69.7|73.3|
|availability|50|250|409.2 (238.2–643.9)|84.4|147.2|174.1|
|availability|100|500|466.1 (241.6–589.5)|159.4|308.2|348.3|
|competing|10|50|255.2 (202.9–582.3)|30.7|40.0|49.2|
|competing|50|250|534.3 (296.3–663.9)|76.2|122.5|142.0|
|competing|100|500|383.0 (264.3–634.2)|190.4|298.5|330.5|
|independent|10|50|272.8 (100.1–375.9)|24.7|85.5|99.1|
|independent|50|250|213.0 (171.5–337.8)|116.0|206.8|249.9|
|retries|10|50|301.7 (104.4–402.3)|25.5|86.9|94.4|
|retries|50|250|429.0 (358.5–561.1)|90.0|118.1|122.0|
|retries|100|500|297.2 (123.0–462.3)|245.0|639.3|703.7|

- **availability:** GET the full 80-seat event. The endpoint also acquires a write lock to check for expiry.
- **competing:** distinct keys, one seat. Each burst must have one creation and N−1 HTTP 409 responses.
- **retries:** one seat and one key. All N responses must be 201 with the same reservation and expiry, including exactly one new hold.
- **independent:** different seat and key per request. All requests must produce distinct holds. Only 10 and 50 clients fit within the 80-seat fixture at the chosen levels.

## How to reproduce

Use the [SQLite checkout with its matching benchmark runner](https://github.com/NadgirVasudevRao/SeatHold/tree/f9f7f4c551da0cdc812ac004e566f6f19521e1c4). The PostgreSQL branch has a different runner. On Windows use WSL with a Linux Python 3.11 installation and a checkout in the Linux filesystem. The existing server harness requires POSIX socket inheritance. Run from the repository root:

```sh
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
python benchmarks/run.py benchmarks/local-run.json
```

Use a new output filename for each run. The script stops on failed assertions or transport errors; only complete runs are saved. No running server is needed. The raw [results](sqlite-v1.0.0.json) contain per-request timings and status codes, burst durations, dependency versions and SHA-256 checksums for the measured code.

## Method and limits

Linux x86_64, Python 3.11.18, SQLite 3.54.1, FastAPI 0.141.1, Uvicorn 0.53.0. The client and server shared a sandbox with one CPU of quota and 1,600 MiB memory limit. Each case starts a fresh server and temporary on-disk database. Three untimed GETs warm up the event endpoint, not the write path. No existing reservations or expired rows are preloaded. Cases are shuffled in each round with seed 1217.

Each client thread sends one loopback request after a shared barrier. Burst timing starts at barrier release and ends with the last decoded response. Client latency measures the HTTP call and JSON decoding, not thread setup. No connection pool is used. Server startup, warm-up, database checks and follow-up verification retries are excluded. The script checks seat ownership, row counts and foreign-key integrity.

These figures include client CPU, scheduling, HTTP and storage costs, not just SQL time. Do not compare these absolute numbers with a run on another machine. For a future comparison rerun both versions on the same host with identical client settings, database contents, worker count and workload. Compare independent writes separately from conflicts. Use an additional large-history dataset before drawing conclusions about expiry indexing.
