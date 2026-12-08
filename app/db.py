from datetime import datetime, timezone
import os
from typing import Generator, Optional

from sqlalchemy.engine import Engine
from sqlmodel import Field, SQLModel, create_engine, Session


DEFAULT_SQLITE_FALLBACK = "sqlite:///./daraja_gateway_dev.db"


class PaymentRow(SQLModel, table=True):
    """Persistent record for STK payments and sandbox B2C payouts."""

    id: Optional[int] = Field(default=None, primary_key=True)
    payment_id: str = Field(index=True, unique=True)
    kind: str = Field(default="payment", index=True)  # "payment" | "payout"
    checkout_request_id: str = Field(index=True, unique=True)
    state: str = Field(index=True)
    amount: int
    currency: str = Field(default="KES")
    phone_number: str
    result_code: Optional[int] = Field(default=None)
    result_desc: Optional[str] = Field(default=None)
    mpesa_receipt_number: Optional[str] = Field(default=None, index=True)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class RawCallbackRow(SQLModel, table=True):
    """Immutable audit log of raw incoming callbacks."""

    id: Optional[int] = Field(default=None, primary_key=True)
    callback_id: str = Field(index=True)
    checkout_request_id: str = Field(index=True)
    result_code: int
    result_desc: str = Field(default="")
    raw_payload_json: str
    received_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class IdempotencyRow(SQLModel, table=True):
    """Persisted idempotency entries bound to canonical payload hashes."""

    id: Optional[int] = Field(default=None, primary_key=True)
    idempotency_key: str = Field(index=True, unique=True)
    payload_hash: str
    response_json: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class WebhookDeliveryRow(SQLModel, table=True):
    """Persisted outgoing merchant webhook delivery and retry schedule."""

    id: Optional[int] = Field(default=None, primary_key=True)
    event_id: str = Field(index=True, unique=True)
    event_type: str
    url: str
    payload_json: str
    status: str = Field(default="retry_scheduled", index=True)
    attempts: int = Field(default=0)
    max_retries: int = Field(default=3)
    next_retry_at: Optional[datetime] = Field(default=None)
    last_status_code: Optional[int] = Field(default=None)
    last_error: Optional[str] = Field(default=None)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


def get_database_url(database_url: str | None = None) -> str:
    """Resolve DATABASE_URL from argument, environment, or local SQLite fallback."""
    url = database_url or os.getenv("DATABASE_URL") or DEFAULT_SQLITE_FALLBACK
    # Normalize legacy postgres:// scheme if supplied in env
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql+psycopg://", 1)
    return url


def create_db_engine(database_url: str | None = None) -> Engine:
    """Create a SQLAlchemy/SQLModel engine for Postgres or SQLite."""
    resolved_url = get_database_url(database_url)
    connect_args = {"check_same_thread": False} if resolved_url.startswith("sqlite") else {}
    return create_engine(resolved_url, echo=False, connect_args=connect_args)


def init_db(engine: Engine) -> None:
    """Create all SQLModel tables if they do not exist yet."""
    SQLModel.metadata.create_all(engine)


def get_session(engine: Engine) -> Generator[Session, None, None]:
    """Yield a transactional SQLModel session."""
    with Session(engine) as session:
        yield session