from datetime import datetime, timedelta, timezone
import json

from app.webhooks import (
    OutgoingWebhookDispatcher,
    WebhookDeliveryResponse,
    WebhookDeliveryStatus,
    build_signature_header,
    verify_signature_header,
)


def test_hmac_signature_verifies_valid_and_rejects_tampered():
    secret = "whsec_sandbox_test_secret_123"
    payload = {"payment_id": "pay_001", "state": "succeeded", "receipt": "SWJ12345"}
    raw_body = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    ts = 1733680000

    header = build_signature_header(raw_body, secret, timestamp=ts)
    assert verify_signature_header(raw_body, secret, header, now_ts=ts + 10) is True
    assert verify_signature_header(raw_body, secret, header, now_ts=ts + 9999) is False
    assert verify_signature_header(raw_body + " ", secret, header, now_ts=ts + 10) is False


def test_webhook_retries_with_backoff_then_delivers():
    start = datetime(2026, 12, 8, 15, 0, 0, tzinfo=timezone.utc)
    secret = "whsec_test_key"
    captured: list[tuple[str, str, dict[str, str]]] = []
    calls = {"n": 0}

    def sender(url: str, body: str, headers: dict[str, str]) -> WebhookDeliveryResponse:
        calls["n"] += 1
        captured.append((url, body, headers))
        if calls["n"] == 1:
            return WebhookDeliveryResponse(status_code=503, body="Service Unavailable")
        return WebhookDeliveryResponse(status_code=200, body="OK")

    dispatcher = OutgoingWebhookDispatcher(
        secret,
        sender,
        max_retries=3,
        base_delay=5.0,
        max_delay=30.0,
        timestamp_fn=lambda: 1733680800,
    )

    event = dispatcher.enqueue(
        event_type="payment.succeeded",
        url="https://merchant.example.test/webhooks",
        payload={"payment_id": "pay_123", "state": "succeeded"},
        now=start,
    )

    dispatcher.deliver_attempt(event, now=start)
    assert event.status == WebhookDeliveryStatus.RETRY_SCHEDULED
    assert event.next_retry_at == start + timedelta(seconds=5.0)

    # Too early to retry
    assert dispatcher.process_due_retries(now=start + timedelta(seconds=2.0)) == []

    # Due at +5s
    retried = dispatcher.process_due_retries(now=start + timedelta(seconds=5.0))
    assert len(retried) == 1
    assert event.status == WebhookDeliveryStatus.DELIVERED
    assert event.attempts == 2

    _, sent_body, sent_headers = captured[-1]
    assert verify_signature_header(
        sent_body,
        secret,
        sent_headers["X-Gateway-Signature"],
        now_ts=1733680800,
    )