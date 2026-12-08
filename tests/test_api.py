from fastapi.testclient import TestClient

from app.api import create_app


def _sample_payment_body() -> dict:
    return {
        "amount": 250,
        "currency": "KES",
        "phone_number": "254708374149",
        "account_reference": "INV-2026-0041",
        "description": "Sandbox checkout",
        "callback_url": "https://merchant.example.test/webhooks/daraja",
    }


def test_create_payment_replay_and_conflict():
    client = TestClient(create_app())
    headers = {"Idempotency-Key": "idem-api-key-001"}
    body = _sample_payment_body()

    first = client.post("/payments", json=body, headers=headers)
    assert first.status_code == 201
    created_data = first.json()
    assert created_data["state"] == "pending"

    replay = client.post("/payments", json=body, headers=headers)
    assert replay.status_code == 201
    assert replay.json()["payment_id"] == created_data["payment_id"]

    mutated = {**body, "amount": 999}
    conflict = client.post("/payments", json=mutated, headers=headers)
    assert conflict.status_code == 409
    assert conflict.json()["error_code"] == "IDEMPOTENCY_CONFLICT"


def test_callback_updates_payment_state_and_blocks_duplicate():
    client = TestClient(create_app())
    headers = {"Idempotency-Key": "idem-api-key-002"}

    payment = client.post("/payments", json=_sample_payment_body(), headers=headers).json()
    payment_id = payment["payment_id"]
    checkout_id = payment["checkout_request_id"]

    cb_payload = {
        "callback_id": "cb_http_001",
        "checkout_request_id": checkout_id,
        "result_code": 0,
        "result_desc": "The service request is processed successfully.",
        "raw_payload": {"mpesa_receipt_number": "SWJ99XYZ11"},
    }

    first_cb = client.post("/callbacks/daraja", json=cb_payload)
    assert first_cb.status_code == 202
    assert first_cb.json()["status"] == "accepted"

    dup_cb = client.post(
        "/callbacks/daraja",
        json={**cb_payload, "callback_id": "cb_http_002"},
    )
    assert dup_cb.status_code == 202
    assert dup_cb.json()["status"] == "accepted"

    fetched = client.get(f"/payments/{payment_id}")
    assert fetched.status_code == 200
    assert fetched.json()["state"] == "succeeded"
    assert fetched.json()["mpesa_receipt_number"] == "SWJ99XYZ11"


def test_unknown_payment_returns_404():
    client = TestClient(create_app())
    res = client.get("/payments/pay_does_not_exist")
    assert res.status_code == 404
    assert res.json()["error_code"] == "PAYMENT_NOT_FOUND"


def test_create_payout_replay_and_conflict():
    client = TestClient(create_app())
    headers = {"Idempotency-Key": "idem-payout-key-001"}
    body = {
        "amount": 1500,
        "currency": "KES",
        "phone_number": "254708374149",
        "occasion": "SupplierSettlement",
        "remarks": "Sandbox B2C payout",
        "callback_url": "https://merchant.example.test/webhooks/daraja-b2c",
    }

    first = client.post("/payouts", json=body, headers=headers)
    assert first.status_code == 201
    created = first.json()
    assert created["state"] == "pending"
    assert created["payout_id"].startswith("po_")

    replay = client.post("/payouts", json=body, headers=headers)
    assert replay.status_code == 201
    assert replay.json()["payout_id"] == created["payout_id"]

    conflict = client.post("/payouts", json={**body, "amount": 2500}, headers=headers)
    assert conflict.status_code == 409
    assert conflict.json()["error_code"] == "IDEMPOTENCY_CONFLICT"

    fetched = client.get(f"/payouts/{created['payout_id']}")
    assert fetched.status_code == 200
    assert fetched.json()["state"] == "pending"