"""PostgreSQL connections, schema, demo event and request-driven expiry."""
import os
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, NullConnectionPool

_pool = None


def utc_now() -> datetime:
    return datetime.now(UTC)


def timestamp(value: datetime) -> str:
    return value.isoformat()


@contextmanager
def database_lifespan():
    global _pool
    # NullConnectionPool opens a new connection per request for the control run.
    pooled = os.getenv('SEATHOLD_POOL', '1') != '0'
    factory = ConnectionPool if pooled else NullConnectionPool
    with factory(os.environ['SEATHOLD_DSN'], min_size=4 if pooled else 0,
                 max_size=10 if pooled else 40, open=False, timeout=10,
                 kwargs={'row_factory': dict_row, 'autocommit': True,
                         'connect_timeout': 5}) as pool:
        _pool = pool
        try:
            setup_database()
            yield
        finally:
            _pool = None


@contextmanager
def connection(*, cleanup=True):
    # The transaction context commits on success and rolls back on HTTP errors.
    with _pool.connection() as db:
        if cleanup:
            expire_reservations(db)
        with db.transaction():
            yield db


def setup_database() -> None:
    with connection(cleanup=False) as db:
        # Serialize initial DDL and seeding when several workers start together.
        db.execute("SELECT pg_advisory_xact_lock(791003)")
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS events (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                venue TEXT NOT NULL,
                city TEXT NOT NULL,
                starts_at TEXT NOT NULL,
                total_seats INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS seats (
                id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                event_id TEXT NOT NULL REFERENCES events(id),
                code TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'available'
                    CHECK (status IN ('available', 'reserved', 'sold')),
                reservation_id TEXT,
                UNIQUE (event_id, code)
            );
            CREATE TABLE IF NOT EXISTS reservations (
                id TEXT PRIMARY KEY,
                event_id TEXT NOT NULL REFERENCES events(id),
                customer_name TEXT NOT NULL,
                status TEXT NOT NULL
                    CHECK (status IN ('reserved', 'confirmed', 'cancelled', 'expired')),
                idempotency_key TEXT NOT NULL UNIQUE,
                expires_at TIMESTAMPTZ NOT NULL,
                created_at TIMESTAMPTZ NOT NULL
            );
            CREATE TABLE IF NOT EXISTS reservation_seats (
                reservation_id TEXT NOT NULL REFERENCES reservations(id),
                seat_id INTEGER NOT NULL REFERENCES seats(id),
                PRIMARY KEY (reservation_id, seat_id)
            );
            CREATE INDEX IF NOT EXISTS idx_seats_event_status
                ON seats(event_id, status);
            CREATE INDEX IF NOT EXISTS idx_reservations_event_status
                ON reservations(event_id, status);
            CREATE INDEX IF NOT EXISTS idx_due_holds
                ON reservations(expires_at) WHERE status = 'reserved';
            CREATE INDEX IF NOT EXISTS idx_seat_owner
                ON seats(reservation_id) WHERE reservation_id IS NOT NULL;
            """
        )
        existing = db.execute("SELECT COUNT(*) AS count FROM events").fetchone()
        if existing and existing["count"] == 0:
            seed_event(db)


def seed_event(db: Connection) -> None:
    event_id = "seathold-demo"
    db.execute(
        """
        INSERT INTO events (id, name, venue, city, starts_at, total_seats)
        VALUES (%s, %s, %s, %s, %s, %s)
        """,
        (
            event_id, "City Music Night", "Riverside Auditorium", "Bengaluru",
            timestamp(utc_now() + timedelta(days=30)), 80,
        ),
    )
    seats = [(event_id, f"{row}{number}") for row in "ABCDEFGH" for number in range(1, 11)]
    db.cursor().executemany("INSERT INTO seats (event_id, code) VALUES (%s, %s)", seats)


def expire_reservations(db: Connection) -> None:
    # Lock due reservations in a fixed order. Complete cleanup before acquiring
    # unrelated booking locks, so cleanup and booking cannot invert seat order.
    db.execute("""
        WITH due AS (
            SELECT id FROM reservations
            WHERE status = 'reserved' AND expires_at <= statement_timestamp()
            ORDER BY id FOR UPDATE
        ), expired AS (
            UPDATE reservations r SET status = 'expired'
            FROM due WHERE r.id = due.id RETURNING r.id
        )
        UPDATE seats s SET status = 'available', reservation_id = NULL
        FROM expired WHERE s.reservation_id = expired.id
    """)
