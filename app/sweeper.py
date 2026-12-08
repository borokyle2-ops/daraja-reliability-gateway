from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable

from app.callbacks import PaymentRecord
from app.state_machine import PaymentState, transition_payment_state


@dataclass(frozen=True)
class SweptPayment:
    """Record of a single payment transitioned to TIMED_OUT by the sweeper."""

    payment_id: str
    checkout_request_id: str
    previous_state: PaymentState
    current_state: PaymentState
    age_seconds: float


@dataclass(frozen=True)
class SweepResult:
    """Summary returned after running a timeout sweep pass."""

    evaluated_count: int
    swept: list[SweptPayment]


class PaymentTimeoutSweeper:
    """Sweeps stale PENDING payments into TIMED_OUT once past timeout_seconds."""

    def __init__(self, timeout_seconds: float = 120.0) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive.")
        self.timeout_seconds = timeout_seconds

    def sweep(
        self,
        payments: Iterable[PaymentRecord],
        created_at_by_payment_id: dict[str, datetime],
        *,
        now: datetime | None = None,
    ) -> SweepResult:
        reference_now = now or datetime.now(timezone.utc)
        if reference_now.tzinfo is None:
            reference_now = reference_now.replace(tzinfo=timezone.utc)

        swept_items: list[SweptPayment] = []
        evaluated = 0

        for payment in payments:
            evaluated += 1
            if payment.state != PaymentState.PENDING:
                continue

            created_at = created_at_by_payment_id.get(payment.payment_id)
            if created_at is None:
                continue
            if created_at.tzinfo is None:
                created_at = created_at.replace(tzinfo=timezone.utc)

            age_seconds = (reference_now - created_at).total_seconds()
            if age_seconds >= self.timeout_seconds:
                previous_state = payment.state
                next_state = transition_payment_state(previous_state, PaymentState.TIMED_OUT)
                payment.state = next_state
                swept_items.append(
                    SweptPayment(
                        payment_id=payment.payment_id,
                        checkout_request_id=payment.checkout_request_id,
                        previous_state=previous_state,
                        current_state=next_state,
                        age_seconds=age_seconds,
                    )
                )

        return SweepResult(evaluated_count=evaluated, swept=swept_items)