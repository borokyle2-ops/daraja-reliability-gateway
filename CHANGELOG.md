# Changelog

All notable changes to Daraja Reliability Gateway are documented here.

## [0.1.0] - 2026-12-08
- Added OpenAPI contract (`openapi.yaml`) and architecture notes (`DECISIONS.md`).
- Implemented deterministic payment state machine (`created`, `pending`, `succeeded`, `failed`, `timed_out`).
- Added canonical SHA-256 payload hashing and `Idempotency-Key` enforcement with `409 Conflict` handling.
- Added async callback ingestion with raw audit capture, deduplication, and `BackgroundTasks` processing.
- Built FastAPI endpoints for payments (`POST /payments`, `GET /payments/{payment_id}`), payouts (`POST /payouts`, `GET /payouts/{payout_id}`), and callbacks (`POST /callbacks/daraja`).
- Added timeout sweeping, capped exponential backoff, status-polling reconciliation, mismatch reporting, and HMAC-SHA256 signed outgoing webhooks.
- Added SQLModel/Postgres schema (`app/db.py`), `.env.example`, `Dockerfile`, `docker-compose.yml`, and GitHub Actions CI.