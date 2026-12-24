from pydantic import BaseModel, Field


class ReserveSeatsRequest(BaseModel):
    customer_name: str = Field(min_length=2, max_length=120, examples=["Demo User"])
    seat_codes: list[str] = Field(min_length=1, max_length=8, examples=[["A1", "A2"]])
    hold_minutes: int = Field(default=10, ge=1, le=30)
    idempotency_key: str | None = Field(
        default=None, min_length=8, max_length=120, examples=["booking-demo-001"]
    )


class EventSummary(BaseModel):
    id: str
    name: str
    venue: str
    city: str
    starts_at: str
    total_seats: int
    available_seats: int
