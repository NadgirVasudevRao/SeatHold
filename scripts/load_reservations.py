"""Bounded burst load test with correctness assertions and JSON measurements."""
import argparse
from collections import Counter
import json
import math
import sys

from reservation_harness import burst, isolated_server, verify


def bounded_int(low, high):
    def parse(value):
        number = int(value)
        if not low <= number <= high:
            raise argparse.ArgumentTypeError(f"must be between {low} and {high}")
        return number
    return parse


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--buyers", type=bounded_int(2, 500), default=100)
    parser.add_argument("--rounds", type=bounded_int(1, 100), default=5)
    args = parser.parse_args()
    reports = []
    for round_number in range(1, args.rounds + 1):
        with isolated_server() as (base, test_dsn):
            for seat, shared in [("A1", False), ("A2", True)]:
                responses, elapsed = burst(base, seat, args.buyers, shared)
                statuses = verify(base, test_dsn, seat, responses, shared)
                latency = sorted(duration * 1000 for _, _, duration in responses)
                report = {
                    "round": round_number,
                    "scenario": "idempotent_retries" if shared else "distinct_buyers",
                    "requests": len(responses),
                    "statuses": dict(statuses),
                    "fresh_holds": 1,
                    "unique_reservations": 1,
                    "requests_per_second": round(len(responses) / elapsed, 2),
                    "latency_ms": {
                        f"p{p}": round(latency[math.ceil(p / 100 * len(latency)) - 1], 2)
                        for p in (50, 95, 99, 100)
                    },
                }
                reports.append(report)
                print(json.dumps(report), flush=True)
    totals = Counter()
    for report in reports:
        totals.update(report["statuses"])
    print(json.dumps({"result": "PASS", "rounds": args.rounds,
                      "burst_requests": args.buyers * args.rounds * 2,
                      "statuses": dict(totals)}))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"FAIL: {error}", file=sys.stderr)
        sys.exit(1)
