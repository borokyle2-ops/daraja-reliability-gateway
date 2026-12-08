from datetime import datetime, timedelta, timezone

from app.callbacks import PaymentRecord
from app.reconciliation import (
    ExternalPaymentSnapshot,
    MismatchCategory,
    ReconciliationJob,
)
from app.state_machine import PaymentState


def test_reconciliation_detects_state_mismatch_missing_receipt_and_stuck_pending():
    now = datetime(2026, 12, 8, 14, 0, 0, tzinfo=timezone.utc)

    matched = PaymentRecord(
        payment_id="pay_ok",
        checkout_request_id="ws_CO_ok",
        state=PaymentState.SUCCEEDED,
        mpesa_receipt_number="SWJ111AAA",
    )
    state_drift = PaymentRecord(
        payment_id="pay_drift",
        checkout_request_id="ws_CO_drift",
        state=PaymentState.FAILED,
    )
    missing_receipt = PaymentRecord(
        payment_id="pay_no_rcpt",
        checkout_request_id="ws_CO_no_rcpt",
        state=PaymentState.SUCCEEDED,
        mpesa_receipt_number=None,
    )
    stuck = PaymentRecord(
        payment_id="pay_stuck",
        checkout_request_id="ws_CO_stuck",
        state=PaymentState.PENDING,
    )

    external = [
        ExternalPaymentSnapshot(
            checkout_request_id="ws_CO_ok",
            state=PaymentState.SUCCEEDED,
            mpesa_receipt_number="SWJ111AAA",
        ),
        ExternalPaymentSnapshot(
            checkout_request_id="ws_CO_drift",
            state=PaymentState.SUCCEEDED,
            mpesa_receipt_number="SWJ222BBB",
        ),
        ExternalPaymentSnapshot(
            checkout_request_id="ws_CO_no_rcpt",
            state=PaymentState.SUCCEEDED,
        ),
        ExternalPaymentSnapshot(
            checkout_request_id="ws_CO_stuck",
            state=PaymentState.PENDING,
        ),
        ExternalPaymentSnapshot(
            checkout_request_id="ws_CO_orphan",
            state=PaymentState.SUCCEEDED,
        ),
    ]

    created_map = {
        "pay_stuck": now - timedelta(seconds=600),
    }

    job = ReconciliationJob(stale_pending_seconds=300.0)
    report = job.run(
        [matched, state_drift, missing_receipt, stuck],
        external,
        created_at_by_payment_id=created_map,
        now=now,
    )
    as_dict = report.to_dict()

    categories = {m.category for m in report.mismatches}
    assert report.matched_count == 1
    assert as_dict["mismatch_count"] == 4
    assert MismatchCategory.STATE_MISMATCH in categories
    assert MismatchCategory.MISSING_RECEIPT in categories
    assert MismatchCategory.STUCK_PENDING in categories
    assert MismatchCategory.UNKNOWN_EXTERNAL_RECORD in categories