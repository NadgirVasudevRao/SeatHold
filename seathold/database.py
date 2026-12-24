"""SQLite connections, schema, demo data, and lazy expiry."""
import os
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Iterator


DATABASE_PATH = Path(
    os.getenv("SEATHOLD_DB_PATH") or Path(__file__).resolve().parents[1] / "data" / "seathold.db"
)


def utc_now() -> datetime:
    return datetime.now(UTC)


def timestamp(value: datetime) -> str:
    return value.isoformat()


@contextmanager
def connection() -> Iterator[sqlite3.Connection]:
    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(DATABASE_PATH), timeout=10, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    try:
        yield db
    finally:
        # Closing an uncommitted connection rolls back a failed request.
        db.close()


def setup_database() -> None:
    with connection() as db:
        db.executescript(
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
                id INTEGER PRIMARY KEY AUTOINCREMENT,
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
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL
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
            """
        )
        existing = db.execute("SELECT COUNT(*) AS count FROM events").fetchone()
        if existing and existing["count"] == 0:
            seed_event(db)


def seed_event(db: sqlite3.Connection) -> None:
    event_id = "seathold-demo"
    db.execute(
        """
        INSERT INTO events (id, name, venue, city, starts_at, total_seats)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            event_id, "City Music Night", "Riverside Auditorium", "Bengaluru",
            timestamp(utc_now() + timedelta(days=30)), 80,
        ),
    )
    seats = [(event_id, f"{row}{number}") for row in "ABCDEFGH" for number in range(1, 11)]
    db.executemany("INSERT INTO seats (event_id, code) VALUES (?, ?)", seats)


def expire_reservations(db: sqlite3.Connection) -> None:
    now = timestamp(utc_now())
    expired = db.execute(
        "SELECT id FROM reservations WHERE status = 'reserved' AND expires_at <= ?",
        (now,),
    ).fetchall()
    if not expired:
        return
    ids = [row["id"] for row in expired]
    placeholders = ",".join("?" for _ in ids)
    db.execute(
        f"UPDATE seats SET status = 'available', reservation_id = NULL "
        f"WHERE reservation_id IN ({placeholders})",
        ids,
    )
    db.execute(
        f"UPDATE reservations SET status = 'expired' WHERE id IN ({placeholders})",
        ids,
    )
