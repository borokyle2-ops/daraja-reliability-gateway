from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
import hashlib
import hmac
import json
from typing import Any, Callable
from uuid import uuid4

from app.sweeper import compute_backoff_seconds


class WebhookDeliveryStatus(str, Enum):
    """Outcome of a webhook delivery attempt or scheduled queue item."""

    DELIVERED = "delivered"
    RETRY_SCHEDULED = "retry_scheduled"
    DEAD_LETTERED = "dead_lettered"


@dataclass(frozen=True)
class WebhookDeliveryResponse:
    """Response returned by a webhook HTTP sender callable."""

    status_code: int
    body: str = ""


@dataclass
class OutgoingWebhookEvent:
    """Outbound merchant webhook event and its retry/delivery state."""

    event_id: str
    event_type: str
    url: str
    payload: dict[str, Any]
    created_at: datetime
    attempts: int = 0
    max_retries: int = 3
    status: WebhookDeliveryStatus = WebhookDeliveryStatus.RETRY_SCHEDULED
    next_retry_at: datetime | None = None
    last_status_code: int | None = None
    last_error: str | None = None


def build_signature_header(
    raw_body: str,
    secret: str,
    *,
    timestamp: int,
) -> str:
    """
    Generate an HMAC-SHA256 signature header incorporating a Unix timestamp
    to prevent replay attacks (format: `t=<unix_ts>,v1=<hex_digest>`).
    """
    if not secret:
        raise ValueError("Webhook signing secret must be non-empty.")
    signed_payload = f"{timestamp}.{raw_body}".encode("utf-8")
    digest = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


def verify_signature_header(
    raw_body: str,
    secret: str,
    signature_header: str,
    *,
    now_ts: int | None = None,
    max_age_seconds: int = 300,
) -> bool:
    """Verify an HMAC-SHA256 signature header and check timestamp freshness."""
    try:
        parts = dict(part.split("=", 1) for part in signature_header.split(",") if "=" in part)
        ts = int(parts["t"])
        provided_sig = parts["v1"]
    except (ValueError, KeyError):
        return False

    if now_ts is not None and abs(now_ts - ts) > max_age_seconds:
        return False

    expected_header = build_signature_header(raw_body, secret, timestamp=ts)
    expected_sig = expected_header.split("v1=", 1)[1]
    return hmac.compare_digest(provided_sig, expected_sig)


class OutgoingWebhookDispatcher:
    """
    Signs and delivers merchant webhooks with capped exponential backoff retries.
    """

    def __init__(
        self,
        signing_secret: str,
        sender: Callable[[str, str, dict[str, str]], WebhookDeliveryResponse],
        *,
        max_retries: int = 3,
        base_delay: float = 2.0,
        max_delay: float = 60.0,
        timestamp_fn: Callable[[], int] | None = None,
    ) -> None:
        if not signing_secret:
            raise ValueError("signing_secret must be non-empty.")
        if max_retries < 0:
            raise ValueError("max_retries must be non-negative.")
        self.signing_secret = signing_secret
        self._sender = sender
        self.max_retries = max_retries
        self.base_delay = base_delay
        self.max_delay = max_delay
        self._timestamp_fn = timestamp_fn or (lambda: int(datetime.now(timezone.utc).timestamp()))
        self.events: list[OutgoingWebhookEvent] = []

    def enqueue(
        self,
        *,
        event_type: str,
        url: str,
        payload: dict[str, Any],
        now: datetime | None = None,
    ) -> OutgoingWebhookEvent:
        ref_now = now or datetime.now(timezone.utc)
        if ref_now.tzinfo is None:
            ref_now = ref_now.replace(tzinfo=timezone.utc)
        event = OutgoingWebhookEvent(
            event_id=f"wh_{uuid4().hex[:12]}",
            event_type=event_type,
            url=url,
            payload=dict(payload),
            created_at=ref_now,
            max_retries=self.max_retries,
        )
        self.events.append(event)
        return event

    def deliver_attempt(
        self,
        event: OutgoingWebhookEvent,
        *,
        now: datetime | None = None,
    ) -> OutgoingWebhookEvent:
        """Execute a single signed delivery attempt and update retry/terminal state."""
        ref_now = now or datetime.now(timezone.utc)
        if ref_now.tzinfo is None:
            ref_now = ref_now.replace(tzinfo=timezone.utc)

        raw_body = json.dumps(event.payload, sort_keys=True, separators=(",", ":"))
        ts = self._timestamp_fn()
        sig_header = build_signature_header(raw_body, self.signing_secret, timestamp=ts)
        headers = {
            "Content-Type": "application/json",
            "X-Webhook-Event": event.event_type,
            "X-Webhook-Delivery-Id": event.event_id,
            "X-Gateway-Signature": sig_header,
        }

        event.attempts += 1

        try:
            response = self._sender(event.url, raw_body, headers)
            event.last_status_code = response.status_code
            is_success = 200 <= response.status_code < 300
        except Exception as exc:  # noqa: BLE001
            is_success = False
            event.last_error = str(exc)

        if is_success:
            event.status = WebhookDeliveryStatus.DELIVERED
            event.next_retry_at = None
            event.last_error = None
            return event

        retries_used = event.attempts - 1
        if retries_used < event.max_retries:
            delay = compute_backoff_seconds(
                retries_used,
                base_delay=self.base_delay,
                max_delay=self.max_delay,
            )
            event.status = WebhookDeliveryStatus.RETRY_SCHEDULED
            event.next_retry_at = ref_now + timedelta(seconds=delay)
        else:
            event.status = WebhookDeliveryStatus.DEAD_LETTERED
            event.next_retry_at = None

        return event

    def process_due_retries(
        self,
        *,
        now: datetime | None = None,
    ) -> list[OutgoingWebhookEvent]:
        """Deliver any queued/retryable events whose retry window has arrived."""
        ref_now = now or datetime.now(timezone.utc)
        if ref_now.tzinfo is None:
            ref_now = ref_now.replace(tzinfo=timezone.utc)

        processed: list[OutgoingWebhookEvent] = []
        for event in self.events:
            if event.status != WebhookDeliveryStatus.RETRY_SCHEDULED:
                continue
            if event.next_retry_at is not None and ref_now < event.next_retry_at:
                continue
            self.deliver_attempt(event, now=ref_now)
            processed.append(event)
        return processed