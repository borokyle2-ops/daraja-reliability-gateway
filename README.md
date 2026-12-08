# Daraja Reliability Gateway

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
