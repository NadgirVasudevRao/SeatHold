from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any
import sqlite3
import uuid

from fastapi import FastAPI, Header, HTTPException, Path as PathParam, status
from fastapi.responses import RedirectResponse

from seathold.database import connection, expire_reservations, setup_database, timestamp, utc_now
from seathold.schemas import EventSummary, ReserveSeatsRequest


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_database()
    yield


app = FastAPI(
    title="SeatHold API",
    version="1.0.0",
    docs_url="/api/docs",
    redoc_url=None,
    openapi_url="/api/openapi.json",
    lifespan=lifespan,
    description=(
        "A SQLite seat-reservation demo with transactions and idempotent creation. "
        "Only pending holds can be confirmed or cancelled. Expiry is lazy: booking "
        "and availability requests release expired holds. No authentication or payments."
    ),
)


@app.get("/", include_in_schema=False)
@app.get("/api", include_in_schema=False)
@app.get("/api/", include_in_schema=False)
@app.get("/api/redoc", include_in_schema=False)
def documentation() -> RedirectResponse:
    return RedirectResponse("/api/docs")


def event_or_404(db: sqlite3.Connection, event_id: str) -> sqlite3.Row:
    event = db.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
    if not event:
        raise HTTPException(status_code=404, detail="Event not found")
    return event


def reservation_payload(
    db: sqlite3.Connection, reservation_id: str, replayed: bool = False
) -> dict[str, Any]:
    reservation = db.execute(
        """
        SELECT r.*, e.name AS event_name, e.venue, e.city
        FROM reservations r JOIN events e ON e.id = r.event_id
        WHERE r.id = ?
        """,
        (reservation_id,),
    ).fetchone()
    if not reservation:
        raise HTTPException(status_code=404, detail="Reservation not found")
    seats = db.execute(
        """
        SELECT s.code FROM seats s
        JOIN reservation_seats rs ON rs.seat_id = s.id
        WHERE rs.reservation_id = ? ORDER BY s.code
        """,
        (reservation_id,),
    ).fetchall()
    return {
        "id": reservation["id"],
        "event_id": reservation["event_id"],
        "event_name": reservation["event_name"],
        "venue": reservation["venue"],
        "city": reservation["city"],
        "customer_name": reservation["customer_name"],
        "seat_codes": [seat["code"] for seat in seats],
        "status": reservation["status"],
        "idempotency_key": reservation["idempotency_key"],
        "expires_at": reservation["expires_at"],
        "created_at": reservation["created_at"],
        "replayed": replayed,
    }


@app.get("/api/healthz", include_in_schema=False)
def health() -> dict[str, str]:
    return {"status": "ok", "service": "seathold"}


@app.get("/api/events", response_model=list[EventSummary], tags=["Events"], summary="List events")
def list_events() -> list[dict[str, Any]]:
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        expire_reservations(db)
        rows = db.execute(
            """
            SELECT e.*,
                   SUM(CASE WHEN s.status = 'available' THEN 1 ELSE 0 END) AS available_seats
            FROM events e JOIN seats s ON s.event_id = e.id
            GROUP BY e.id ORDER BY e.starts_at
            """
        ).fetchall()
        db.commit()
        return [dict(row) for row in rows]


@app.get("/api/events/{event_id}", tags=["Events"], summary="View seats and availability")
def get_event(event_id: str = PathParam(min_length=1)) -> dict[str, Any]:
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        event = event_or_404(db, event_id)
        expire_reservations(db)
        seats = db.execute(
            "SELECT code, status FROM seats WHERE event_id = ? ORDER BY code", (event_id,),
        ).fetchall()
        db.commit()
        return {
            **dict(event),
            "seats": [dict(seat) for seat in seats],
            "available_seats": sum(seat["status"] == "available" for seat in seats),
        }


@app.post("/api/events/{event_id}/reservations", status_code=status.HTTP_201_CREATED,
          tags=["Reservations"], summary="Reserve seats temporarily")
def reserve_seats(
    request: ReserveSeatsRequest,
    event_id: str = PathParam(min_length=1),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    effective_key = idempotency_key or request.idempotency_key
    if not effective_key:
        raise HTTPException(
            status_code=400,
            detail="Idempotency-Key header or idempotency_key body field is required",
        )
    seat_codes = list(dict.fromkeys(code.strip().upper() for code in request.seat_codes))
    if len(seat_codes) != len(request.seat_codes):
        raise HTTPException(status_code=400, detail="seat_codes must be unique")
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        event_or_404(db, event_id)
        expire_reservations(db)
        prior = db.execute(
            "SELECT id FROM reservations WHERE idempotency_key = ?", (effective_key,),
        ).fetchone()
        if prior:
            payload = reservation_payload(db, prior["id"], replayed=True)
            db.commit()
            return payload
        placeholders = ",".join("?" for _ in seat_codes)
        seats = db.execute(
            f"SELECT id, code, status FROM seats WHERE event_id = ? AND code IN ({placeholders})",
            [event_id, *seat_codes],
        ).fetchall()
        missing = sorted(set(seat_codes) - {seat["code"] for seat in seats})
        if missing:
            raise HTTPException(
                status_code=404, detail=f"Unknown seat code(s): {', '.join(missing)}",
            )
        unavailable = [seat["code"] for seat in seats if seat["status"] != "available"]
        if unavailable:
            raise HTTPException(
                status_code=409,
                detail=f"Seat(s) are no longer available: {', '.join(sorted(unavailable))}",
            )
        reservation_id = str(uuid.uuid4())
        now = utc_now()
        expires_at = now + timedelta(minutes=request.hold_minutes)
        db.execute(
            """
            INSERT INTO reservations
              (id, event_id, customer_name, status, idempotency_key, expires_at, created_at)
            VALUES (?, ?, ?, 'reserved', ?, ?, ?)
            """,
            (reservation_id, event_id, request.customer_name.strip(), effective_key,
             timestamp(expires_at), timestamp(now)),
        )
        for seat in seats:
            db.execute(
                "UPDATE seats SET status = 'reserved', reservation_id = ? WHERE id = ?",
                (reservation_id, seat["id"]),
            )
            db.execute(
                "INSERT INTO reservation_seats (reservation_id, seat_id) VALUES (?, ?)",
                (reservation_id, seat["id"]),
            )
        payload = reservation_payload(db, reservation_id)
        db.commit()
        return payload


@app.get("/api/reservations/{reservation_id}", tags=["Reservations"],
         summary="View a reservation, including its history")
def get_reservation(reservation_id: str = PathParam(min_length=1)) -> dict[str, Any]:
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        expire_reservations(db)
        payload = reservation_payload(db, reservation_id)
        db.commit()
        return payload


@app.post("/api/reservations/{reservation_id}/confirm", tags=["Reservations"],
          summary="Confirm a pending hold (no payment)")
def confirm_reservation(reservation_id: str) -> dict[str, Any]:
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        expire_reservations(db)
        reservation = db.execute(
            "SELECT status FROM reservations WHERE id = ?", (reservation_id,),
        ).fetchone()
        if not reservation:
            raise HTTPException(status_code=404, detail="Reservation not found")
        if reservation["status"] != "reserved":
            raise HTTPException(
                status_code=409,
                detail=f"Reservation cannot be confirmed from '{reservation['status']}' state",
            )
        db.execute("UPDATE reservations SET status = 'confirmed' WHERE id = ?", (reservation_id,))
        db.execute("UPDATE seats SET status = 'sold' WHERE reservation_id = ?", (reservation_id,))
        payload = reservation_payload(db, reservation_id)
        db.commit()
        return payload


@app.post("/api/reservations/{reservation_id}/cancel", tags=["Reservations"],
          summary="Cancel a pending hold and release seats")
def cancel_reservation(reservation_id: str) -> dict[str, Any]:
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        expire_reservations(db)
        reservation = db.execute(
            "SELECT status FROM reservations WHERE id = ?", (reservation_id,),
        ).fetchone()
        if not reservation:
            raise HTTPException(status_code=404, detail="Reservation not found")
        if reservation["status"] != "reserved":
            raise HTTPException(
                status_code=409,
                detail=f"Reservation cannot be cancelled from '{reservation['status']}' state",
            )
        db.execute("UPDATE reservations SET status = 'cancelled' WHERE id = ?", (reservation_id,))
        db.execute(
            "UPDATE seats SET status = 'available', reservation_id = NULL WHERE reservation_id = ?",
            (reservation_id,),
        )
        payload = reservation_payload(db, reservation_id)
        db.commit()
        return payload


@app.get("/api/metrics", include_in_schema=False)
def metrics() -> dict[str, Any]:
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        expire_reservations(db)
        counts = db.execute(
            """
            SELECT COUNT(*) AS total_reservations,
              SUM(status = 'reserved') AS active_reservations,
              SUM(status = 'confirmed') AS confirmed_reservations,
              SUM(status = 'expired') AS expired_reservations,
              SUM(status = 'cancelled') AS cancelled_reservations
            FROM reservations
            """
        ).fetchone()
        seats = db.execute(
            """
            SELECT COUNT(*) AS total_seats,
              SUM(status = 'available') AS available_seats,
              SUM(status = 'reserved') AS reserved_seats,
              SUM(status = 'sold') AS sold_seats FROM seats
            """
        ).fetchone()
        db.commit()
        return {
            "reservations": {key: counts[key] or 0 for key in counts.keys()},
            "seats": {key: seats[key] or 0 for key in seats.keys()},
            "generated_at": timestamp(utc_now()),
        }
