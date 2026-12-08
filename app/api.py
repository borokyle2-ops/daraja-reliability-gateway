from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from fastapi import BackgroundTasks, FastAPI, Header, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.callbacks import CallbackProcessor, PaymentRecord
from app.idempotency import (
    IdempotencyConflictError,
    IdempotencyError,
    InMemoryIdempotencyStore,
)
from app.state_machine import PaymentState, transition_payment_state


class CreatePaymentPayload(BaseModel):
    amount: int = Field(..., gt=0)
    currency: str = Field(default="KES")
    phone_number: str = Field(..., min_length=9)
    account_reference: str = Field(..., min_length=1, max_length=64)
    description: str | None = Field(default=None, max_length=128)
    callback_url: str = Field(..., min_length=5)


class CreatePayoutPayload(BaseModel):
    amount: int = Field(..., gt=0)
    currency: str = Field(default="KES")
    phone_number: str = Field(..., min_length=9)
    occasion: str = Field(..., min_length=1, max_length=64)
    remarks: str | None = Field(default=None, max_length=128)
    callback_url: str = Field(..., min_length=5)


class DarajaCallbackPayload(BaseModel):
    callback_id: str = Field(..., min_length=1)
    checkout_request_id: str = Field(..., min_length=1)
    result_code: int
    result_desc: str = Field(default="")
    raw_payload: dict[str, Any] = Field(default_factory=dict)


def _error_response(
    status_code: int,
    error_code: str,
    message: str,
    correlation_id: str,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "error_code": error_code,
            "message": message,
            "correlation_id": correlation_id,
        },
    )


def create_app(
    idempotency_store: InMemoryIdempotencyStore[dict[str, Any]] | None = None,
    callback_processor: CallbackProcessor | None = None,
) -> FastAPI:
    app = FastAPI(title="Daraja Reliability Gateway", version="0.1.0")

    store = idempotency_store or InMemoryIdempotencyStore[dict[str, Any]]()
    processor = callback_processor or CallbackProcessor()
    payments_by_id: dict[str, PaymentRecord] = {}
    payouts_by_id: dict[str, PaymentRecord] = {}

    @app.post("/payments", status_code=status.HTTP_201_CREATED)
    async def create_payment(
        body: CreatePaymentPayload,
        request: Request,
        idempotency_key: str = Header(..., alias="Idempotency-Key"),
        x_correlation_id: str | None = Header(default=None, alias="X-Correlation-ID"),
    ) -> dict[str, Any]:
        correlation_id = x_correlation_id or f"corr_{uuid4().hex[:12]}"
        payload_dict = body.model_dump()

        def _initiate() -> dict[str, Any]:
            now_iso = datetime.now(timezone.utc).isoformat()
            payment_id = f"pay_{uuid4().hex[:12]}"
            checkout_request_id = f"ws_CO_{uuid4().hex[:12]}"

            state = PaymentState.CREATED
            state = transition_payment_state(state, PaymentState.PENDING)

            record = PaymentRecord(
                payment_id=payment_id,
                checkout_request_id=checkout_request_id,
                state=state,
            )
            payments_by_id[payment_id] = record
            processor.register_payment(record)

            return {
                "payment_id": payment_id,
                "state": state.value,
                "amount": body.amount,
                "currency": body.currency,
                "phone_number": body.phone_number,
                "account_reference": body.account_reference,
                "checkout_request_id": checkout_request_id,
                "result_code": None,
                "result_desc": None,
                "mpesa_receipt_number": None,
                "created_at": now_iso,
                "updated_at": now_iso,
            }

        try:
            outcome = store.execute(idempotency_key, payload_dict, _initiate)
        except IdempotencyError as exc:
            return _error_response(  # type: ignore[return-value]
                status.HTTP_400_BAD_REQUEST,
                "INVALID_IDEMPOTENCY_KEY",
                str(exc),
                correlation_id,
            )
        except IdempotencyConflictError as exc:
            return _error_response(  # type: ignore[return-value]
                status.HTTP_409_CONFLICT,
                "IDEMPOTENCY_CONFLICT",
                exc.message,
                correlation_id,
            )

        return outcome.value

    @app.get("/payments/{payment_id}", status_code=status.HTTP_200_OK)
    async def get_payment(
        payment_id: str,
        x_correlation_id: str | None = Header(default=None, alias="X-Correlation-ID"),
    ) -> dict[str, Any]:
        correlation_id = x_correlation_id or f"corr_{uuid4().hex[:12]}"
        record = payments_by_id.get(payment_id)
        if record is None:
            return _error_response(  # type: ignore[return-value]
                status.HTTP_404_NOT_FOUND,
                "PAYMENT_NOT_FOUND",
                f"Payment '{payment_id}' was not found.",
                correlation_id,
            )

        return {
            "payment_id": record.payment_id,
            "state": record.state.value,
            "checkout_request_id": record.checkout_request_id,
            "result_code": record.result_code,
            "result_desc": record.result_desc,
            "mpesa_receipt_number": record.mpesa_receipt_number,
        }

    @app.post("/payouts", status_code=status.HTTP_201_CREATED)
    async def create_payout(
        body: CreatePayoutPayload,
        idempotency_key: str = Header(..., alias="Idempotency-Key"),
        x_correlation_id: str | None = Header(default=None, alias="X-Correlation-ID"),
    ) -> dict[str, Any]:
        correlation_id = x_correlation_id or f"corr_{uuid4().hex[:12]}"
        payload_dict = body.model_dump()

        def _initiate_payout() -> dict[str, Any]:
            now_iso = datetime.now(timezone.utc).isoformat()
            payout_id = f"po_{uuid4().hex[:12]}"
            conversation_id = f"AG_{uuid4().hex[:12]}"

            state = PaymentState.CREATED
            state = transition_payment_state(state, PaymentState.PENDING)

            record = PaymentRecord(
                payment_id=payout_id,
                checkout_request_id=conversation_id,
                state=state,
            )
            payouts_by_id[payout_id] = record
            processor.register_payment(record)

            return {
                "payout_id": payout_id,
                "state": state.value,
                "amount": body.amount,
                "currency": body.currency,
                "phone_number": body.phone_number,
                "occasion": body.occasion,
                "remarks": body.remarks,
                "conversation_id": conversation_id,
                "result_code": None,
                "result_desc": None,
                "mpesa_receipt_number": None,
                "created_at": now_iso,
                "updated_at": now_iso,
            }

        try:
            outcome = store.execute(idempotency_key, payload_dict, _initiate_payout)
        except IdempotencyError as exc:
            return _error_response(  # type: ignore[return-value]
                status.HTTP_400_BAD_REQUEST,
                "INVALID_IDEMPOTENCY_KEY",
                str(exc),
                correlation_id,
            )
        except IdempotencyConflictError as exc:
            return _error_response(  # type: ignore[return-value]
                status.HTTP_409_CONFLICT,
                "IDEMPOTENCY_CONFLICT",
                exc.message,
                correlation_id,
            )

        return outcome.value

    @app.get("/payouts/{payout_id}", status_code=status.HTTP_200_OK)
    async def get_payout(
        payout_id: str,
        x_correlation_id: str | None = Header(default=None, alias="X-Correlation-ID"),
    ) -> dict[str, Any]:
        correlation_id = x_correlation_id or f"corr_{uuid4().hex[:12]}"
        record = payouts_by_id.get(payout_id)
        if record is None:
            return _error_response(  # type: ignore[return-value]
                status.HTTP_404_NOT_FOUND,
                "PAYOUT_NOT_FOUND",
                f"Payout '{payout_id}' was not found.",
                correlation_id,
            )

        return {
            "payout_id": record.payment_id,
            "state": record.state.value,
            "conversation_id": record.checkout_request_id,
            "result_code": record.result_code,
            "result_desc": record.result_desc,
            "mpesa_receipt_number": record.mpesa_receipt_number,
        }

    @app.post("/callbacks/daraja", status_code=status.HTTP_202_ACCEPTED)
    async def receive_daraja_callback(
        body: DarajaCallbackPayload,
        background_tasks: BackgroundTasks,
        x_correlation_id: str | None = Header(default=None, alias="X-Correlation-ID"),
    ) -> dict[str, Any]:
        correlation_id = x_correlation_id or f"corr_{uuid4().hex[:12]}"
        try:
            event = processor.capture_raw_callback(
                callback_id=body.callback_id,
                checkout_request_id=body.checkout_request_id,
                result_code=body.result_code,
                result_desc=body.result_desc,
                raw_payload=body.raw_payload or body.model_dump(),
            )
        except KeyError:
            return _error_response(  # type: ignore[return-value]
                status.HTTP_404_NOT_FOUND,
                "CHECKOUT_NOT_FOUND",
                f"Unknown checkout_request_id '{body.checkout_request_id}'.",
                correlation_id,
            )

        background_tasks.add_task(
            processor.process_captured_event,
            event,
            dedupe_by_checkout_id=True,
        )

        return {
            "status": "accepted",
            "callback_id": event.callback_id,
            "checkout_request_id": event.checkout_request_id,
            "correlation_id": correlation_id,
        }

    return app


app = create_app()