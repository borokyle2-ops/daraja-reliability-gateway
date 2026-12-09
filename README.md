# Daraja Reliability Gateway

[![CI](https://github.com/borokyle2-ops/daraja-reliability-gateway/actions/workflows/ci.yml/badge.svg)](https://github.com/borokyle2-ops/daraja-reliability-gateway/actions/workflows/ci.yml)

A contract-first, sandbox-only reliability layer for mobile money STK Push and B2C payout workflows built with **Python**, **FastAPI**, **Pydantic**, and **SQLModel**.

> **Sandbox & Simulation Notice:** This project is built strictly for **sandbox and simulation workflows**. Do **not** connect live production credentials, real merchant shortcodes, or real customer funds.

---

## Why This Exists

Mobile money payment and payout integrations fail in subtle ways under network retries, delayed callbacks, and asynchronous status updates:

* **Duplicate & out-of-order callbacks:** Gateways can deliver callbacks more than once or after a transaction has already moved to a terminal state.
* **Silent pending transactions:** A payment or payout left in `pending` without a timeout sweeper or active status check leaves application state ambiguous.
* **Unsafe retries:** Clients retrying `POST` requests after network timeouts risk double-initiating charges or payouts unless idempotency keys are payload-bound.
* **Unverified outbound notifications:** Downstream systems need signed, timestamp-checked webhook events with retry and dead-letter handling.

---

## Architecture Flow

```text
Merchant / Client
       │
       ▼  (Idempotency-Key + canonical SHA-256 payload hash)
FastAPI Gateway (app/api.py)
  ├── State Machine (created -> pending -> succeeded | failed | timed_out)
  ├── Callback Ingestion & Raw Audit Log (app/callbacks.py)
  ├── Timeout Sweeper, Backoff & Status Poller (app/sweeper.py)
  ├── Reconciliation & Mismatch Reporting (app/reconciliation.py)
  └── Signed Outgoing Webhooks: HMAC-SHA256 + Retries (app/webhooks.py)
       │
       ▼
SQLModel / PostgreSQL (app/db.py)

API & OpenAPI Contract: See openapi.yaml for endpoint schemas and DECISIONS.md for architectural trade-offs.

Release Notes: See CHANGELOG.md for v0.1.0 details.

1. Clone and Run Tests Locally
git clone https://github.com/borokyle2-ops/daraja-reliability-gateway.git
cd daraja-reliability-gateway
py -m pip install -r requirements.txt
py -m pytest -v

2. Configure Environment Variables
Copy-Item .env.example .env

3. Run with Docker Compose (API + PostgreSQL)
docker compose up -d --build
docker compose ps

When running locally without Docker, you can start the FastAPI server directly:
py -m uvicorn app.api:app --reload --host 127.0.0.1 --port 8000

Key Endpoints & Idempotency Behavior
POST /payments — Initiate a sandbox STK Push payment (Idempotency-Key required; matching key + payload replays response, matching key + different payload returns 409 Conflict).

GET /payments/{payment_id} — Fetch current state (created, pending, succeeded, failed, timed_out) and receipt details.

POST /payouts — Initiate a sandbox B2C payout with idempotency enforcement.

GET /payouts/{payout_id} — Fetch payout status and result metadata.

POST /callbacks/daraja — Ingest sandbox callbacks asynchronously, record raw events for audit, deduplicate repeats, and ignore late callbacks after terminal/timeout states.

Example payment request with an idempotency key:
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/payments" `
  -Headers @{ "Idempotency-Key" = "pay-idem-001"; "Content-Type" = "application/json" } `
  -Body '{"amount": 250, "currency": "KES", "phone_number": "254700000000"}'

Environment Variables
Variable    Default / Example    Purpose
APP_ENV    sandbox    Runtime environment mode (sandbox only).

DATABASE_URL    postgresql+psycopg://gateway:gateway@db:5432/daraja_gateway    Connection string for PostgreSQL (or SQLite fallback in local dev/tests).

WEBHOOK_SIGNING_SECRET    whsec_change_me_for_local_sandbox    Shared secret used to sign outbound HMAC-SHA256 webhooks.

DARAJA_TIMEOUT_SECONDS    120    Threshold after which stale pending items are eligible for timeout sweep.

DARAJA_MAX_RETRIES    3    Maximum retry attempts for polling / webhook delivery before dead-lettering.

DARAJA_BACKOFF_BASE_SECONDS    1.0    Base delay for exponential retry backoff.

DARAJA_BACKOFF_MAX_SECONDS    30.0    Upper cap on exponential retry backoff delay.

Outbound Webhook Signature Verification
Outgoing webhooks include timestamped HMAC-SHA256 headers (t=<unix_timestamp>,v1=<hex_digest>) over <timestamp>.<raw_body>. Verify both the signature and timestamp age to block tampering and replay attempts:

import hashlib
import hmac
import time


def verify_webhook(raw_body: bytes, signature_header: str, secret: str, max_age_seconds: int = 300) -> bool:
    parts = dict(item.split("=", 1) for item in signature_header.split(",") if "=" in item)
    ts = int(parts.get("t", "0"))
    sig = parts.get("v1", "")
    if not ts or not sig or abs(int(time.time()) - ts) > max_age_seconds:
        return False

    signed_payload = f"{ts}.".encode("utf-8") + raw_body
    expected = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig)

Project Structure
app/api.py — FastAPI routes for payments, payouts, status lookups, and callbacks.

app/callbacks.py — Callback ingestion, raw event recording, deduplication, and terminal-state guards.

app/sweeper.py — Stale pending timeout sweeper, exponential backoff calculator, and status polling.

app/reconciliation.py — Discrepancy detection across expected state, receipts, and stuck transactions.

app/webhooks.py — HMAC-SHA256 signature generation/verification (t=...,v1=...) and retry scheduling.

app/db.py — SQLModel schema and engine/session helpers for PostgreSQL / SQLite.

tests/ — Unit and API test suite (pytest).

Scope: v0.1.0 vs. v0.2.0
Included in v0.1.0: OpenAPI contract (openapi.yaml), architecture decision notes (DECISIONS.md), idempotency + state machine logic, async callback handling, sweeper/backoff/reconciliation/webhooks modules, SQLModel schema (app/db.py), Docker/Compose files, GitHub Actions CI, and 42 passing tests.

Planned for v0.2.0: Full route-level persistence wiring from app/db.py into FastAPI endpoints, database-backed integration tests, background worker scheduling, and structured observability/metrics.
