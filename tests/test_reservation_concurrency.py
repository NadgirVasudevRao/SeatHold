"""Real-HTTP concurrency tests; run from the repository root."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from reservation_harness import burst, isolated_server, verify


class ReservationConcurrencyTests(unittest.TestCase):
    def check_race(self, shared_key, key_in_body=False):
        with isolated_server() as (base, test_dsn):
            responses, _ = burst(base, "A1", 40, shared_key, key_in_body)
            verify(base, test_dsn, "A1", responses, shared_key)

    def test_distinct_buyers_exactly_one_winner(self):
        self.check_race(shared_key=False)

    def test_simultaneous_header_retries_one_reservation(self):
        self.check_race(shared_key=True)

    def test_simultaneous_body_retries_one_reservation(self):
        self.check_race(shared_key=True, key_in_body=True)


if __name__ == "__main__":
    unittest.main()
