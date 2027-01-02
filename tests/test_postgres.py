"""PostgreSQL-specific checks using real HTTP calls and independent sessions."""
import sys
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from reservation_harness import ENDPOINT, isolated_server, request


def reserve(base, codes, key):
    return request(base, ENDPOINT, {'customer_name': 'Test Buyer', 'seat_codes': codes}, key)


def race(*calls):
    gate = threading.Barrier(len(calls))

    def run(call):
        gate.wait(timeout=10)
        return call()

    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        return list(pool.map(run, calls))


class PostgresTests(unittest.TestCase):
    def setUp(self):
        self.base, self.dsn = self.enterContext(isolated_server())

    def test_different_seat_can_be_booked_while_first_is_locked(self):
        with psycopg.connect(self.dsn) as locker:
            locker.execute("SELECT id FROM seats WHERE code='A1' FOR UPDATE")
            self.assertEqual(reserve(self.base, ['B1'], 'other-seat')[0], 201)

    def test_opposite_seat_order_one_winner(self):
        results = race(lambda: reserve(self.base, ['A1', 'A2'], 'forward-key'),
                       lambda: reserve(self.base, ['A2', 'A1'], 'reverse-key'))
        self.assertEqual(sorted(r[0] for r in results), [201, 409])
        with psycopg.connect(self.dsn) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM reservations').fetchone(), (1,))
            self.assertEqual(db.execute('SELECT count(*) FROM reservation_seats').fetchone(), (2,))

    def test_failed_attempt_does_not_consume_key(self):
        _, first, _ = reserve(self.base, ['A1'], 'initial-hold')
        self.assertEqual(reserve(self.base, ['A1', 'A2'], 'retry-after-conflict')[0], 409)
        path = '/api/reservations/' + first['id']
        self.assertEqual(request(self.base, path + '/cancel', {})[0], 200)
        code, second, _ = reserve(self.base, ['A1', 'A2'], 'retry-after-conflict')
        self.assertEqual(code, 201)
        self.assertFalse(second['replayed'])
        self.assertEqual(second['seat_codes'], ['A1', 'A2'])

    def test_confirm_cancel_race(self):
        _, hold, _ = reserve(self.base, ['A1'], 'transition-test')
        path = '/api/reservations/' + hold['id']
        results = race(lambda: request(self.base, path + '/confirm', {}),
                       lambda: request(self.base, path + '/cancel', {}))
        self.assertEqual(sorted(r[0] for r in results), [200, 409])
        winner = next(body['status'] for c, body, _ in results if c == 200)
        expected = {'confirmed': 'sold', 'cancelled': 'available'}[winner]
        self.assertEqual(request(self.base, path)[1]['status'], winner)
        self.assertEqual(request(self.base, '/api/metrics')[1]['seats'][expected + '_seats'],
                         1 if expected == 'sold' else 80)

    def test_expiry_cleanup_and_rebooking(self):
        _, old, _ = reserve(self.base, ['A1'], 'expired-hold')
        with psycopg.connect(self.dsn) as db:
            db.execute("UPDATE reservations SET expires_at=now()-interval '1 minute' WHERE id=%s", (old['id'],))
        results = race(lambda: reserve(self.base, ['A1'], 'new-hold-1'),
                       lambda: reserve(self.base, ['A1'], 'new-hold-2'),
                       lambda: request(self.base, '/api/events'))
        self.assertEqual(sorted(r[0] for r in results), [200, 201, 409])
        winner = next(body['id'] for c, body, _ in results if c == 201)
        self.assertEqual(request(self.base, '/api/reservations/' + old['id'])[1]['status'], 'expired')
        with psycopg.connect(self.dsn) as db:
            self.assertEqual(db.execute("SELECT reservation_id FROM seats WHERE code='A1'").fetchone(), (winner,))
