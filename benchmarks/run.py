"""SeatHold PostgreSQL benchmark. Run from the repository root on Linux, WSL or macOS."""
import concurrent.futures as futures
import hashlib
import importlib.metadata
import json
import math
import platform
import random
import psycopg
import os
import statistics
import sys
import threading
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from reservation_harness import ENDPOINT, isolated_server, request, require, verify

EVENT = '/api/events/seathold-demo'
ROUNDS = 5
SEED = 1217
CASES = [(s, n) for s in ('availability', 'competing', 'retries', 'independent')
         for n in (10, 50, 100) if s != 'independent' or n <= 80]


def read_limit(name):
    file = Path('/sys/fs/cgroup') / name
    return file.read_text().strip() if file.exists() else None


def run_case(scenario, n, repeat):
    with isolated_server() as (base, path):
        for _ in range(3):
            code, event, _ = request(base, EVENT)
            require(code == 200 and event['available_seats'] == 80, 'Initial state')
        seats = sorted(s['code'] for s in event['seats'])
        start = []
        gate = threading.Barrier(n, action=lambda: start.append(time.perf_counter()))

        def send(i):
            seat = seats[i] if scenario == 'independent' else 'A1'
            key = 'test-A1-shared-key' if scenario == 'retries' else f'test-{seat}-buyer-{i:06d}'
            payload = {'customer_name': 'Concurrent Buyer', 'seat_codes': [seat]}
            gate.wait(timeout=30)
            if scenario == 'availability':
                response = request(base, EVENT)
            else:
                response = request(base, ENDPOINT, payload, key)
            return response, time.perf_counter()

        with futures.ThreadPoolExecutor(max_workers=n) as pool:
            responses, ends = zip(*pool.map(send, range(n)))
        elapsed = max(ends) - start[0]
        if scenario in ('competing', 'retries'):
            verify(base, path, 'A1', responses, scenario == 'retries')
            expected = 1
        elif scenario == 'availability':
            require(all(c == 200 and body == event for c, body, _ in responses), 'Seat map changed')
            expected = 0
        else:
            expected = n
            for i, (c, body, _) in enumerate(responses):
                require(c == 201 and body['status'] == 'reserved' and not body['replayed']
                        and body['seat_codes'] == [seats[i]], 'Independent hold failed')
        owners = {(body['seat_codes'][0], body['id']) for c, body, _ in responses if c == 201}
        with psycopg.connect(path) as db:
            require(set(db.execute("SELECT code, reservation_id FROM seats WHERE status='reserved'")) == owners,
                    'Stored ownership differs from response')
            require(db.execute('SELECT COUNT(*) FROM reservations').fetchone()[0] == expected == len(owners), 'Hold count')
            require(db.execute('SELECT COUNT(*) FROM reservation_seats').fetchone()[0] == expected, 'Link count')
            require(not db.execute("SELECT 1 FROM seats WHERE status='sold'").fetchall(), 'Unexpected sale')
        return dict(scenario=scenario, clients=n, repeat=repeat, burst_seconds=elapsed, rps=n/elapsed,
                    fresh_holds=expected, statuses=dict(Counter(c for c, _, _ in responses)),
                    samples=[dict(status=c, ms=sec*1000, replayed=body.get('replayed')) for c, body, sec in responses])


def summarize(rows):
    for scenario, n in CASES:
        group = [r for r in rows if (r['scenario'], r['clients']) == (scenario, n)]
        require(len(group) == ROUNDS, 'Incomplete group')
        lat = sorted(sample['ms'] for r in group for sample in r['samples'])
        rates = [r['rps'] for r in group]
        print(scenario, n, *(round(x, 2) for x in (min(rates), statistics.median(rates), max(rates))),
              *(round(lat[math.ceil(len(lat)*p/100)-1], 2) for p in (50, 95, 99)))


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit('Usage: python benchmarks/run.py NEW_OUTPUT.json')
    output = Path(sys.argv[1])
    if output.exists():
        sys.exit('Choose a new output filename; existing results are never overwritten.')
    files = list((ROOT/'seathold').glob('*.py')) + [ROOT/'scripts/reservation_harness.py', ROOT/'requirements.txt', Path(__file__)]
    meta = dict(os=platform.system(), arch=platform.machine(), python=platform.python_version(),
                pool=os.getenv('SEATHOLD_POOL', '1'), cpu_max=read_limit('cpu.max'), memory_max=read_limit('memory.max'),
                versions={p:importlib.metadata.version(p) for p in ('fastapi','uvicorn','pydantic','starlette','anyio','psycopg','psycopg-pool')},
                sha256={str(f.relative_to(ROOT)):hashlib.sha256(f.read_bytes()).hexdigest() for f in files},
                rounds=ROUNDS, seed=SEED)
    with psycopg.connect(os.environ['SEATHOLD_TEST_DSN']) as db:
        meta['postgres'] = db.info.server_version
    rows = []
    rand = random.Random(SEED)
    for repeat in range(1, ROUNDS+1):
        for s, n in rand.sample(CASES, len(CASES)):
            rows.append(run_case(s,n,repeat))
        print('Completed round', repeat, flush=True)
    print('scenario clients min_rps median_rps max_rps p50_ms p95_ms p99_ms')
    summarize(rows)
    with output.open('x') as file:
        json.dump(dict(environment=meta, runs=rows), file, indent=2)
