"""Real-HTTP concurrency checks; uses a fresh schema on a dedicated test database."""
from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import uuid

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from urllib.error import HTTPError
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
ENDPOINT = "/api/events/seathold-demo/reservations"


def require(condition, message):
    # Unlike assert, this remains active with python -O.
    if not condition:
        raise AssertionError(message)


def request(base, path, payload=None, key=None):
    headers = {"Content-Type": "application/json"}
    if key is not None:
        headers["Idempotency-Key"] = key
    req = Request(
        base + path,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers=headers,
    )
    start = time.perf_counter()
    try:
        response = urlopen(req, timeout=30)
    except HTTPError as error:
        response = error
    with response:
        return response.status, json.loads(response.read()), time.perf_counter() - start


@contextmanager
def test_schema():
    dsn = os.environ['SEATHOLD_TEST_DSN']
    name = 'test_' + uuid.uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as admin:
        require(admin.info.dbname.endswith('_test'), 'Use a dedicated database ending in _test')
        admin.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(name)))
        try:
            yield make_conninfo(dsn, options=f'-c search_path={name}')
        finally:
            admin.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(name)))


@contextmanager
def isolated_server():
    """Use a private schema and an isolated localhost Uvicorn server per run."""
    with test_schema() as test_dsn:
        with socket.socket() as listener, tempfile.TemporaryFile(mode="w+") as log:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            if os.name == "nt":
                # Windows cannot pass the listening socket to a child with pass_fds.
                # Release the reserved port and let Uvicorn bind it in the child.
                listener.close()
                server_args = ["--host", "127.0.0.1", "--port", str(port)]
                popen_options = {}
            else:
                listener.listen(1024)
                server_args = ["--fd", str(listener.fileno())]
                popen_options = {"pass_fds": (listener.fileno(),)}

            base = f"http://127.0.0.1:{port}"
            process = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "seathold.main:app",
                 *server_args, "--workers", "1", "--no-access-log"],
                cwd=ROOT,
                env={**os.environ, "SEATHOLD_DSN": test_dsn},
                stdout=log,
                stderr=log,
                **popen_options,
            )
            try:
                deadline = time.monotonic() + 15
                while True:
                    if process.poll() is not None or time.monotonic() > deadline:
                        raise RuntimeError("Isolated API failed to start")
                    try:
                        with urlopen(base + "/api/healthz", timeout=0.2) as response:
                            if response.status == 200:
                                break
                    except (OSError, TimeoutError):
                        time.sleep(0.05)
                yield base, test_dsn
            except BaseException:
                log.seek(0)
                print(log.read(), file=sys.stderr)
                raise
            finally:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()

def burst(base, seat, buyers, shared_key=False, key_in_body=False):
    barrier = threading.Barrier(buyers)

    def send(index):
        key = f"test-{seat}-" + ("shared-key" if shared_key else f"buyer-{index:06d}")
        payload = {"customer_name": "Concurrent Buyer", "seat_codes": [seat]}
        if key_in_body:
            payload["idempotency_key"] = key
        barrier.wait(timeout=30)
        return request(base, ENDPOINT, payload, None if key_in_body else key)

    start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=buyers) as pool:
        responses = list(pool.map(send, range(buyers)))
    return responses, time.perf_counter() - start


def verify(base, test_dsn, seat, responses, shared_key):
    statuses = Counter(code for code, _, _ in responses)
    expected = {201: len(responses)} if shared_key else {201: 1, 409: len(responses) - 1}
    require(dict(statuses) == expected, f"Unexpected statuses: {dict(statuses)}; wanted {expected}")
    successes = [body for code, body, _ in responses if code == 201]
    ids = {body["id"] for body in successes}
    require(len(ids) == 1, f"Multiple reservation IDs: {ids}")
    require(sum(body["replayed"] is False for body in successes) == 1,
            "Expected exactly one fresh hold")
    require(sum(body["replayed"] is True for body in successes) == len(successes) - 1,
            "All other successful responses must be replays")
    original = next(body for body in successes if body["replayed"] is False)
    for body in successes:
        require({k: v for k, v in body.items() if k != "replayed"} ==
                {k: v for k, v in original.items() if k != "replayed"},
                "Replay changed the reservation payload")
        require(body["status"] == "reserved" and body["seat_codes"] == [seat],
                f"Incorrect hold payload: {body}")
    for code, body, _ in responses:
        if code == 409:
            require(body.get("detail") == f"Seat(s) are no longer available: {seat}",
                    f"Unexpected conflict: {body}")
    code, replay, _ = request(
        base, ENDPOINT, {"customer_name": "Concurrent Buyer", "seat_codes": [seat]},
        original["idempotency_key"],
    )
    require(code == 201 and replay == {**original, "replayed": True},
            "Sequential retry did not return the original reservation")
    with psycopg.connect(test_dsn) as db:
        seat_row = db.execute(
            "SELECT id, status, reservation_id FROM seats WHERE event_id=%s AND code=%s",
            ("seathold-demo", seat),
        ).fetchone()
        require(seat_row is not None and seat_row[1:] == ("reserved", original["id"]),
                f"Incorrect seat ownership: {seat_row}")
        links = db.execute(
            "SELECT reservation_id FROM reservation_seats WHERE seat_id=%s", (seat_row[0],)
        ).fetchall()
        require(links == [(original["id"],)], f"Duplicate reservation links: {links}")
        rows = db.execute(
            "SELECT id, status FROM reservations WHERE idempotency_key LIKE %s",
            (f"test-{seat}-%",),
        ).fetchall()
        require(rows == [(original["id"], "reserved")],
                f"Losing requests or retries persisted extra reservations: {rows}")
        require(db.execute("SELECT count(*) FROM seats WHERE reservation_id=%s", (original["id"],)).fetchone()[0] == 1,
                "Unexpected ownership count")
    return statuses
