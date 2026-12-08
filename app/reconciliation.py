from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Iterable

from app.callbacks import PaymentRecord
from app.state_machine import PaymentState


class MismatchCategory(str, Enum):
    """Types of discrepancies found during reconciliation."""

    STATE_MISMATCH = "state_mismatch"
    MISSING_RECEIPT = "missing_receipt"
    STUCK_PENDING = "stuck_pending"
    UNKNOWN_EXTERNAL_RECORD = "unknown_external_record"


@dataclass(frozen=True)
class ExternalPaymentSnapshot:
    """External/provider-side view of a transaction used for reconciliation."""

    checkout_request_id: str
    state: PaymentState
    mpesa_receipt_number: str | None = None
    amount: int | None = None


@dataclass(frozen=True)
class MismatchItem:
    """Single discrepancy identified between gateway and external records."""

    payment_id: str | None
    checkout_request_id: str
    category: MismatchCategory
    gateway_state: str | None
    external_state: str | None
    detail: str


@dataclass(frozen=True)
class ReconciliationReport:
    """Structured mismatch report produced by a reconciliation run."""

    generated_at: str
    total_gateway_records: int
    total_external_records: int
    matched_count: int
    mismatches: list[MismatchItem]

    def to_dict(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at,
            "total_gateway_records": self.total_gateway_records,
            "total_external_records": self.total_external_records,
            "matched_count": self.matched_count,
            "mismatch_count": len(self.mismatches),
            "mismatches": [
                {
                    **asdict(item),
                    "category": item.category.value,
                }
                for item in self.mismatches
            ],
        }


class ReconciliationJob:
    """Compares gateway payment records against external snapshots and builds a report."""

    def __init__(self, stale_pending_seconds: float = 300.0) -> None:
        if stale_pending_seconds <= 0:
            raise ValueError("stale_pending_seconds must be positive.")
        self.stale_pending_seconds = stale_pending_seconds

    def run(
        self,
        gateway_payments: Iterable[PaymentRecord],
        external_snapshots: Iterable[ExternalPaymentSnapshot],
        *,
        created_at_by_payment_id: dict[str, datetime] | None = None,
        now: datetime | None = None,
    ) -> ReconciliationReport:
        ref_now = now or datetime.now(timezone.utc)
        if ref_now.tzinfo is None:
            ref_now = ref_now.replace(tzinfo=timezone.utc)

        created_map = created_at_by_payment_id or {}
        gateway_list = list(gateway_payments)
        external_list = list(external_snapshots)

        external_by_checkout: dict[str, ExternalPaymentSnapshot] = {
            snap.checkout_request_id: snap for snap in external_list
        }
        gateway_by_checkout: dict[str, PaymentRecord] = {
            rec.checkout_request_id: rec for rec in gateway_list
        }

        mismatches: list[MismatchItem] = []
        matched_count = 0

        for rec in gateway_list:
            ext = external_by_checkout.get(rec.checkout_request_id)
            item_mismatches: list[MismatchItem] = []

            if rec.state == PaymentState.SUCCEEDED and not rec.mpesa_receipt_number:
                item_mismatches.append(
                    MismatchItem(
                        payment_id=rec.payment_id,
                        checkout_request_id=rec.checkout_request_id,
                        category=MismatchCategory.MISSING_RECEIPT,
                        gateway_state=rec.state.value,
                        external_state=ext.state.value if ext else None,
                        detail="Gateway marked succeeded without an M-Pesa receipt number.",
                    )
                )

            created_at = created_map.get(rec.payment_id)
            if rec.state == PaymentState.PENDING and created_at is not None:
                norm_created = (
                    created_at.replace(tzinfo=timezone.utc)
                    if created_at.tzinfo is None
                    else created_at.astimezone(timezone.utc)
                )
                age = (ref_now - norm_created).total_seconds()
                if age >= self.stale_pending_seconds:
                    item_mismatches.append(
                        MismatchItem(
                            payment_id=rec.payment_id,
                            checkout_request_id=rec.checkout_request_id,
                            category=MismatchCategory.STUCK_PENDING,
                            gateway_state=rec.state.value,
                            external_state=ext.state.value if ext else None,
                            detail=f"Payment remained pending for {age:.1f}s (>= {self.stale_pending_seconds:.1f}s).",
                        )
                    )

            if ext is not None and ext.state != rec.state:
                item_mismatches.append(
                    MismatchItem(
                        payment_id=rec.payment_id,
                        checkout_request_id=rec.checkout_request_id,
                        category=MismatchCategory.STATE_MISMATCH,
                        gateway_state=rec.state.value,
                        external_state=ext.state.value,
                        detail=f"Gateway state '{rec.state.value}' differs from external state '{ext.state.value}'.",
                    )
                )

            if item_mismatches:
                mismatches.extend(item_mismatches)
            else:
                matched_count += 1

        for snap in external_list:
            if snap.checkout_request_id not in gateway_by_checkout:
                mismatches.append(
                    MismatchItem(
                        payment_id=None,
                        checkout_request_id=snap.checkout_request_id,
                        category=MismatchCategory.UNKNOWN_EXTERNAL_RECORD,
                        gateway_state=None,
                        external_state=snap.state.value,
                        detail="External record has no matching gateway payment record.",
                    )
                )

        return ReconciliationReport(
            generated_at=ref_now.isoformat(),
            total_gateway_records=len(gateway_list),
            total_external_records=len(external_list),
            matched_count=matched_count,
            mismatches=mismatches,
        )