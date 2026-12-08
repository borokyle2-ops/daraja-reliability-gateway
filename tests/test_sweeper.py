from datetime import datetime, timedelta, timezone

from app.callbacks import CallbackOutcomeStatus, CallbackProcessor, PaymentRecord
from app.state_machine import PaymentState
from app.sweeper import PaymentTimeoutSweeper


def test_sweeper_times_out_stale_pending_and_ignores_fresh_or_terminal():
    base_time = datetime(2026, 12, 8, 12, 0, 0, tzinfo=timezone.utc)

    stale_pending = PaymentRecord(
        payment_id="pay_stale",
        checkout_request_id="ws_CO_stale",
        state=PaymentState.PENDING,
    )
    fresh_pending = PaymentRecord(
        payment_id="pay_fresh",
        checkout_request_id="ws_CO_fresh",
        state=PaymentState.PENDING,
    )
    already_succeeded = PaymentRecord(
        payment_id="pay_done",
        checkout_request_id="ws_CO_done",
        state=PaymentState.SUCCEEDED,
    )

    timestamps = {
        "pay_stale": base_time - timedelta(seconds=150),
        "pay_fresh": base_time - timedelta(seconds=30),
        "pay_done": base_time - timedelta(seconds=300),
    }

    sweeper = PaymentTimeoutSweeper(timeout_seconds=120.0)
    result = sweeper.sweep(
        [stale_pending, fresh_pending, already_succeeded],
        timestamps,
        now=base_time,
    )

    assert result.evaluated_count == 3
    assert [item.payment_id for item in result.swept] == ["pay_stale"]
    assert stale_pending.state == PaymentState.TIMED_OUT
    assert fresh_pending.state == PaymentState.PENDING
    assert already_succeeded.state == PaymentState.SUCCEEDED


def test_late_callback_after_sweep_is_ignored():
    base_time = datetime(2026, 12, 8, 12, 0, 0, tzinfo=timezone.utc)
    payment = PaymentRecord(
        payment_id="pay_late_cb",
        checkout_request_id="ws_CO_late_cb",
        state=PaymentState.PENDING,
    )
    timestamps = {"pay_late_cb": base_time - timedelta(seconds=180)}

    sweeper = PaymentTimeoutSweeper(timeout_seconds=120.0)
    sweeper.sweep([payment], timestamps, now=base_time)
    assert payment.state == PaymentState.TIMED_OUT

    processor = CallbackProcessor()
    processor.register_payment(payment)
    cb_result = processor.ingest_callback(
        callback_id="cb_after_sweep",
        checkout_request_id="ws_CO_late_cb",
        result_code=0,
        result_desc="Late success",
        raw_payload={"result_code": 0},
    )

    assert cb_result.status == CallbackOutcomeStatus.IGNORED_TRANSITION
    assert cb_result.current_state == PaymentState.TIMED_OUT