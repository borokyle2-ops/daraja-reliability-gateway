from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Iterable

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


@dataclass(frozen=True)
class StatusQueryOutcome:
    """Result returned by a Daraja transaction-status lookup client."""

    result_code: int
    result_desc: str = ""
    mpesa_receipt_number: str | None = None


@dataclass(frozen=True)
class ReconciledPayment:
    """Result of checking a stale PENDING payment via status lookup."""

    payment_id: str
    checkout_request_id: str
    previous_state: PaymentState
    current_state: PaymentState
    attempts_used: int
    mpesa_receipt_number: str | None = None
    reason: str = ""


@dataclass(frozen=True)
class ReconciliationSweepResult:
    """Summary of a sweep pass that queries transaction status with retries."""

    evaluated_count: int
    reconciled: list[ReconciledPayment] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)


def _normalize_utc(dt: datetime) -> datetime:
    """Attach UTC timezone if a naive datetime is supplied."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def compute_backoff_seconds(
    attempt: int,
    *,
    base_delay: float = 1.0,
    max_delay: float = 30.0,
) -> float:
    """
    Calculate exponential backoff delay with a hard cap for 0-indexed attempt numbers.

    Example (base_delay=1.0, max_delay=30.0):
    attempt 0 -> 1.0s, attempt 1 -> 2.0s, attempt 2 -> 4.0s, ..., capped at 30.0s.
    """
    if attempt < 0:
        raise ValueError("attempt must be non-negative.")
    if base_delay <= 0 or max_delay <= 0:
        raise ValueError("base_delay and max_delay must be positive.")
    return min(base_delay * (2**attempt), max_delay)


class PaymentTimeoutSweeper:
    """Sweeps stale PENDING payments directly into TIMED_OUT once past timeout_seconds."""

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
        reference_now = _normalize_utc(now or datetime.now(timezone.utc))
        swept_items: list[SweptPayment] = []
        evaluated = 0

        for payment in payments:
            evaluated += 1
            if payment.state != PaymentState.PENDING:
                continue

            created_at = created_at_by_payment_id.get(payment.payment_id)
            if created_at is None:
                continue

            age_seconds = (reference_now - _normalize_utc(created_at)).total_seconds()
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


class StatusPollingSweeper:
    """
    Sweeps stale PENDING payments by querying transaction status with capped retries,
    falling back to TIMED_OUT when still pending or when status lookups exhaust retries.
    """

    def __init__(
        self,
        *,
        timeout_seconds: float = 120.0,
        max_retries: int = 3,
        base_delay: float = 1.0,
        max_delay: float = 30.0,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive.")
        if max_retries < 0:
            raise ValueError("max_retries must be non-negative.")
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.base_delay = base_delay
        self.max_delay = max_delay
        self._sleep_fn = sleep_fn or (lambda _seconds: None)

    def _query_with_backoff(
        self,
        checkout_request_id: str,
        status_checker: Callable[[str], StatusQueryOutcome],
    ) -> tuple[StatusQueryOutcome | None, int, Exception | None]:
        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                outcome = status_checker(checkout_request_id)
                return outcome, attempt + 1, None
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if attempt < self.max_retries:
                    delay = compute_backoff_seconds(
                        attempt,
                        base_delay=self.base_delay,
                        max_delay=self.max_delay,
                    )
                    self._sleep_fn(delay)
        return None, self.max_retries + 1, last_exc

    def sweep_and_reconcile(
        self,
        payments: Iterable[PaymentRecord],
        created_at_by_payment_id: dict[str, datetime],
        status_checker: Callable[[str], StatusQueryOutcome],
        *,
        now: datetime | None = None,
    ) -> ReconciliationSweepResult:
        reference_now = _normalize_utc(now or datetime.now(timezone.utc))
        reconciled: list[ReconciledPayment] = []
        errors: dict[str, str] = {}
        evaluated = 0

        for payment in payments:
            evaluated += 1
            if payment.state != PaymentState.PENDING:
                continue

            created_at = created_at_by_payment_id.get(payment.payment_id)
            if created_at is None:
                continue

            if (reference_now - _normalize_utc(created_at)).total_seconds() < self.timeout_seconds:
                continue

            previous_state = payment.state
            outcome, attempts_used, err = self._query_with_backoff(
                payment.checkout_request_id,
                status_checker,
            )

            if outcome is None:
                next_state = transition_payment_state(previous_state, PaymentState.TIMED_OUT)
                payment.state = next_state
                errors[payment.payment_id] = str(err) if err else "Status check failed."
                reconciled.append(
                    ReconciledPayment(
                        payment_id=payment.payment_id,
                        checkout_request_id=payment.checkout_request_id,
                        previous_state=previous_state,
                        current_state=next_state,
                        attempts_used=attempts_used,
                        reason="Status check retries exhausted; marked timed_out.",
                    )
                )
                continue

            if outcome.result_code == 0:
                next_state = transition_payment_state(previous_state, PaymentState.SUCCEEDED)
                payment.state = next_state
                payment.result_code = outcome.result_code
                payment.result_desc = outcome.result_desc or "Reconciled as succeeded."
                if outcome.mpesa_receipt_number:
                    payment.mpesa_receipt_number = outcome.mpesa_receipt_number
                reason = "Reconciled via transaction status query as succeeded."
            elif "pending" in outcome.result_desc.lower():
                next_state = transition_payment_state(previous_state, PaymentState.TIMED_OUT)
                payment.state = next_state
                payment.result_desc = outcome.result_desc
                reason = "Still pending after timeout window; marked timed_out."
            else:
                next_state = transition_payment_state(previous_state, PaymentState.FAILED)
                payment.state = next_state
                payment.result_code = outcome.result_code
                payment.result_desc = outcome.result_desc or "Reconciled as failed."
                reason = "Reconciled via transaction status query as failed."

            reconciled.append(
                ReconciledPayment(
                    payment_id=payment.payment_id,
                    checkout_request_id=payment.checkout_request_id,
                    previous_state=previous_state,
                    current_state=next_state,
                    attempts_used=attempts_used,
                    mpesa_receipt_number=payment.mpesa_receipt_number,
                    reason=reason,
                )
            )

        return ReconciliationSweepResult(
            evaluated_count=evaluated,
            reconciled=reconciled,
            errors=errors,
        )