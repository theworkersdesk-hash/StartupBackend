"""Payments router — Razorpay Founders Club ₹199 gate fee.

Flow (PAYMENTS_ENABLED=true):
1. Founder creates a submission → state QUEUED, paid=false.
2. `POST /api/payments/order/{submission_id}` → Razorpay order + Payment row.
3. Browser runs Razorpay Checkout with the returned order id.
4. Razorpay calls `POST /api/payments/webhook` (signed) → we flip
   `submission.paid=true` and write a ledger row. The pipeline then claims it.

The webhook is unauthenticated by session (Razorpay calls it server-to-server)
but is authenticated by the HMAC-SHA256 signature — that check is mandatory.
"""
from __future__ import annotations

import json
import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_session
from app.dependencies import get_current_founder
from app.models import Payment, Submission, SubmissionLedger, User
from app.services import payments as payments_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/payments", tags=["payments"])


@router.post("/order/{submission_id}")
async def create_payment_order(
    submission_id: uuid.UUID,
    founder: User = Depends(get_current_founder),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Create (or reuse) a Razorpay order for a submission's gate fee."""
    submission = (
        await session.execute(
            select(Submission).where(
                Submission.id == submission_id,
                Submission.founder_id == founder.id,
            )
        )
    ).scalar_one_or_none()
    if submission is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Submission not found")
    if submission.paid:
        return {"already_paid": True, "submission_id": str(submission.id)}
    if not settings.PAYMENTS_ENABLED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Payments are disabled in this environment; submission requires no fee.",
        )

    try:
        order = await payments_service.create_order(receipt=str(submission.id))
    except payments_service.PaymentConfigError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))

    session.add(
        Payment(
            submission_id=submission.id,
            founder_id=founder.id,
            amount_inr=settings.GATE_FEE_INR,
            currency="INR",
            provider="razorpay",
            provider_order_id=order.get("id"),
            status="CREATED",
        )
    )
    await session.commit()
    return {
        "order_id": order.get("id"),
        "key_id": settings.RAZORPAY_KEY_ID,
        "amount_inr": settings.GATE_FEE_INR,
        "amount_paise": payments_service.gate_fee_paise(),
        "currency": "INR",
    }


async def _mark_paid(session: AsyncSession, *, order_id: str, payment_id: str | None) -> bool:
    """Flip the matching Payment + Submission to paid. Idempotent."""
    payment = (
        await session.execute(
            select(Payment).where(Payment.provider_order_id == order_id)
        )
    ).scalar_one_or_none()
    if payment is None:
        logger.warning("payment webhook: no Payment for order_id=%s", order_id)
        return False
    if payment.status == "PAID":
        return True  # already processed — idempotent replay

    payment.status = "PAID"
    payment.provider_payment_id = payment_id

    submission = (
        await session.execute(select(Submission).where(Submission.id == payment.submission_id))
    ).scalar_one_or_none()
    if submission is not None and not submission.paid:
        submission.paid = True
        session.add(
            SubmissionLedger(
                submission_id=submission.id,
                from_state=submission.state,
                to_state=submission.state,
                actor="system",
                reason="payment_captured",
                extra={"order_id": order_id, "payment_id": payment_id},
            )
        )
    await session.commit()
    return True


@router.post("/webhook")
async def razorpay_webhook(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Razorpay server-to-server webhook. Authenticated by HMAC signature."""
    raw = await request.body()
    signature = request.headers.get("X-Razorpay-Signature", "")
    if not payments_service.verify_webhook_signature(raw_body=raw, signature=signature):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid webhook signature")

    try:
        event = json.loads(raw.decode() or "{}")
    except json.JSONDecodeError:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Malformed payload")

    event_type = event.get("event", "")
    # We care about capture/paid events. Extract order + payment ids defensively.
    entity = (
        event.get("payload", {}).get("payment", {}).get("entity")
        or event.get("payload", {}).get("order", {}).get("entity")
        or {}
    )
    order_id = entity.get("order_id") or entity.get("id")
    payment_id = entity.get("id") if entity.get("order_id") else None

    if event_type in {"payment.captured", "order.paid"} and order_id:
        await _mark_paid(session, order_id=order_id, payment_id=payment_id)
        return {"received": True, "processed": True}

    # Acknowledge other events so Razorpay stops retrying.
    return {"received": True, "processed": False}
