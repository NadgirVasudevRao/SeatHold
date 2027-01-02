# SQLite and PostgreSQL: local burst comparison

Same client workload on three configurations, each with 55 bursts and 2,700 timed requests. All three completed with 330 fresh holds, 785 same-key replays, 785 expected conflicts and 800 seat maps. No duplicate allocation or unexpected HTTP status was observed. A conflict is not a successful booking.

Each cell shows **median burst requests/s · pooled p95 milliseconds**. Higher rates and lower latency are better. See [all 165 bursts](comparison.csv) for timings and status counts. The p95 below uses individual requests, not averages of the CSV percentiles.

| Scenario | Clients | SQLite v1 | PostgreSQL control | PostgreSQL pooled |
|---|---:|---:|---:|---:|
| availability | 10 | 566.6 · 19.4 | 121.7 · 86.3 | 349.9 · 39.2 |
| availability | 50 | 479.5 · 100.5 | 116.1 · 416.7 | 379.4 · 221.3 |
| availability | 100 | 480.2 · 192.3 | 117.0 · 856.5 | 480.7 · 249.4 |
| competing | 10 | 461.4 · 26.5 | 109.6 · 93.4 | 159.4 · 68.4 |
| competing | 50 | 579.7 · 133.7 | 102.8 · 501.9 | 279.2 · 235.1 |
| competing | 100 | 498.3 · 176.5 | 102.3 · 956.3 | 275.3 · 365.2 |
| independent | 10 | 262.3 · 39.6 | 95.4 · 102.7 | 148.2 · 80.1 |
| independent | 50 | 345.4 · 149.4 | 94.4 · 566.0 | 176.2 · 298.0 |
| retries | 10 | 362.0 · 27.0 | 103.3 · 107.5 | 180.7 · 57.0 |
| retries | 50 | 534.6 · 91.4 | 97.2 · 771.3 | 272.9 · 387.4 |
| retries | 100 | 435.2 · 200.7 | 103.0 · 981.0 | 283.9 · 375.8 |

## Interpretation

At 50 independent buyers, pooling raised PostgreSQL median throughput from 94.4 to 176.2 requests/s, and p95 fell from 566.0 to 298.0 ms. SQLite still led at 345.4 requests/s and 149.4 ms. SQLite had lower p95 in all 11 cases. The reason to consider PostgreSQL here is finer-grained locking, not a demonstrated speedup over SQLite: the test suite holds a lock on A1 while another session books B1. The small local fixture does not establish which system would scale better under sustained traffic.

## Method

- Linux x86_64, one CPU quota, 1,600 MiB memory limit, Python 3.11.18, one Uvicorn worker, local HTTP. Client and server share resources; PostgreSQL 16.16 runs locally over a Unix socket with normal durability settings. SQLite uses a temporary on-disk file.
- Ran the [SQLite checkout](https://github.com/NadgirVasudevRao/SeatHold/tree/f9f7f4c551da0cdc812ac004e566f6f19521e1c4), then the PostgreSQL control, then the pooled configuration. This is a new same-host comparison, not the earlier SQLite report. Configuration order was not randomized. Results include HTTP, scheduling, client and database work, not just query time.
- Both PostgreSQL runs use identical queries, indexes and row locks. The control uses a null pool with up to 40 concurrent connections, no idle reserve. The optimized setting keeps 4–10 connections and queues excess work. This compares two connection-management policies, not just index performance or a pure database-engine change.
- Five repeats, seeded case order, fresh server and 80 seats per burst. Three untimed GETs, then one synchronized request per client. Throughput runs from barrier release to the final decoded response. Excludes startup, warm-up and verification. Percentiles use nearest rank.
- Availability: read full seat map. Competing: unique keys for one seat, one winner. Retries: same key and seat, one fresh hold. Independent: one distinct seat per buyer, so 100 clients would exceed the fixture. Each burst checks persisted ownership and reservation counts.
- Do not extrapolate to sustained traffic or large histories. The expiry index is present in both PostgreSQL configurations; this small fixture does not test historical-data growth.

## Reproduce

On Linux or WSL, use a separate checkout and Python environment for the SQLite revision above. Install its requirements and run `python benchmarks/run.py sqlite-local.json`. In the PostgreSQL checkout follow the root README to create a dedicated test database and set `SEATHOLD_TEST_DSN`. Then run:

```sh
SEATHOLD_POOL=0 python benchmarks/run.py control-local.json
SEATHOLD_POOL=1 python benchmarks/run.py pooled-local.json
```

Choose unused output names. The runners store environment details, source checksums and individual timings, and print the summary. Rerun all three on the same machine before drawing hardware-specific conclusions.
