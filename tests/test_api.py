"""HTTP regression tests on disposable databases; unittest and psycopg."""
import psycopg
import sys
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from reservation_harness import ENDPOINT, isolated_server, request


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.server = isolated_server()
        self.base, self.test_dsn = self.server.__enter__()
        self.addCleanup(self.server.__exit__, None, None, None)

    def reserve(self, seats=None, key="api-test-key-001", **extra):
        return request(self.base, ENDPOINT, {
            "customer_name": "Test Buyer", "seat_codes": seats or ["A1"], **extra,
        }, key)

    def seat(self, code):
        status, event, _ = request(self.base, "/api/events/seathold-demo")
        self.assertEqual(status, 200)
        return next(s["status"] for s in event["seats"] if s["code"] == code)

    def backdate(self, reservation_id):
        with psycopg.connect(self.test_dsn) as db:
            db.execute(
                "UPDATE reservations SET expires_at=%s WHERE id=%s",
                ("2000-01-01T00:00:00+00:00", reservation_id),
            )

    def test_startup_docs_redirects_and_removed_frontend(self):
        self.assertEqual(request(self.base, "/api/healthz")[1],
                         {"status": "ok", "service": "seathold"})
        with urlopen(self.base + "/api/openapi.json") as response:
            self.assertEqual(response.status, 200)
        _, schema, _ = request(self.base, "/api/openapi.json")
        self.assertEqual(schema["info"]["title"], "SeatHold API")
        self.assertEqual(schema["info"]["version"], "2.0.0")
        self.assertIn(ENDPOINT.replace("seathold-demo", "{event_id}"), schema["paths"])
        for path in ("/", "/api", "/api/", "/api/redoc", "/api/docs"):
            with urlopen(self.base + path) as response:
                self.assertTrue(response.url.endswith("/api/docs"))
                html = response.read().decode()
                self.assertIn("swagger-ui", html)
                self.assertIn("/api/openapi.json", html)
                self.assertNotIn("<style>", html)
        for path in ("/api/static/app.js", "/api/static/app.css", "/api/static/index.html"):
            with self.assertRaises(HTTPError) as error:
                urlopen(self.base + path)
            self.assertEqual(error.exception.code, 404)
            error.exception.close()

    def test_confirm_and_terminal_states(self):
        status, hold, _ = self.reserve(["A1", "A2"])
        self.assertEqual(status, 201)
        self.assertEqual(self.seat("A1"), "reserved")
        path = f"/api/reservations/{hold['id']}"
        status, confirmed, _ = request(self.base, path + "/confirm", {})
        self.assertEqual((status, confirmed["status"]), (200, "confirmed"))
        self.assertEqual(self.seat("A1"), "sold")
        self.assertEqual(self.seat("A2"), "sold")
        for action in ("confirm", "cancel"):
            self.assertEqual(request(self.base, path + "/" + action, {})[0], 409)
        _, replay, _ = self.reserve(["A1", "A2"])
        self.assertEqual(replay["id"], hold["id"])
        self.assertEqual(replay["status"], "confirmed")
        self.assertTrue(replay["replayed"])

    def test_cancel_releases_seats_and_keeps_history(self):
        _, hold, _ = self.reserve(["A1", "A2"])
        path = f"/api/reservations/{hold['id']}"
        status, cancelled, _ = request(self.base, path + "/cancel", {})
        self.assertEqual((status, cancelled["status"]), (200, "cancelled"))
        self.assertEqual(self.seat("A1"), "available")
        self.assertEqual(self.seat("A2"), "available")
        status, replacement, _ = self.reserve(["A1"], key="replacement-key-002")
        self.assertEqual(status, 201)
        self.assertNotEqual(replacement["id"], hold["id"])
        self.assertEqual(request(self.base, path)[1]["seat_codes"], ["A1", "A2"])
        self.assertEqual(request(self.base, path + "/confirm", {})[0], 409)
        self.assertEqual(request(self.base, path + "/cancel", {})[0], 409)

    def test_expiry_releases_seats_and_preserves_retry_identity(self):
        _, hold, _ = self.reserve()
        self.backdate(hold["id"])
        path = f"/api/reservations/{hold['id']}"
        self.assertEqual(request(self.base, path)[1]["status"], "expired")
        self.assertEqual(self.seat("A1"), "available")
        for action in ("confirm", "cancel"):
            self.assertEqual(request(self.base, path + "/" + action, {})[0], 409)
        _, replay, _ = self.reserve()
        self.assertEqual(replay["id"], hold["id"])
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["status"], "expired")

    def test_availability_expires_holds_without_reservation_lookup(self):
        _, hold, _ = self.reserve()
        self.backdate(hold["id"])
        self.assertEqual(request(self.base, "/api/events")[1][0]["available_seats"], 80)
        self.assertEqual(self.seat("A1"), "available")

    def test_failed_multiseat_request_is_atomic(self):
        self.assertEqual(self.reserve(["A1"])[0], 201)
        self.assertEqual(self.reserve(["A1", "A2"], key="atomic-fail-001")[0], 409)
        self.assertEqual(self.seat("A2"), "available")
        self.assertEqual(self.reserve(["A2", "Z9"], key="atomic-fail-002")[0], 404)
        self.assertEqual(self.seat("A2"), "available")
        with psycopg.connect(self.test_dsn) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM reservations").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM reservation_seats").fetchone()[0], 1)

    def test_validation_and_missing_resources(self):
        self.assertEqual(self.reserve(key=None)[0], 400)
        for extra in ({"hold_minutes": 0}, {"hold_minutes": 31}, {"customer_name": "X"}):
            self.assertEqual(self.reserve(**extra)[0], 422)
        self.assertEqual(self.reserve(["A1", "a1"])[0], 400)
        self.assertEqual(self.reserve(["Z9"])[0], 404)
        self.assertEqual(request(self.base, "/api/events/missing")[0], 404)
        for suffix in ("", "/confirm", "/cancel"):
            self.assertEqual(
                request(self.base, "/api/reservations/missing" + suffix,
                        {} if suffix else None)[0], 404,
            )

    def test_body_key_header_precedence_and_normalization(self):
        status, hold, _ = self.reserve([" a1 "], key=None, idempotency_key="body-key-001")
        self.assertEqual((status, hold["seat_codes"]), (201, ["A1"]))
        _, replay, _ = self.reserve(["A1"], key=None, idempotency_key="body-key-001")
        self.assertEqual(replay["id"], hold["id"])
        self.assertTrue(replay["replayed"])
        _, other, _ = self.reserve(["A2"], key="header-key-001", idempotency_key="body-key-001")
        self.assertEqual(other["idempotency_key"], "header-key-001")
        self.assertFalse(other["replayed"])

    def test_existing_key_with_changed_payload_replays_existing_hold(self):
        # A replay uses the stored reservation, even if the requested seats change.
        _, original, _ = self.reserve(["A1"])
        _, replay, _ = self.reserve(["A2"], customer_name="Another Buyer")
        self.assertEqual(replay, {**original, "replayed": True})
        self.assertEqual(self.seat("A2"), "available")


if __name__ == "__main__":
    unittest.main()
