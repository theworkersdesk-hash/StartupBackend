"""Payment gateway tests — signature verification + webhook capture flow."""
from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from types import SimpleNamespace

from sqlalchemy import select

from app.config import settings
from app.database import async_session_maker
from app.models import Payment, Submission
from app.routers.payments import _mark_paid
from app.services import payments as payments_service


def _patch_secrets(monkeypatch, *, webhook="", key_secret=""):
    """Settings is a frozen dataclass, so swap the module-level reference."""
    monkeypatch.setattr(
        payments_service,
        "settings",
        SimpleNamespace(
            RAZORPAY_WEBHOOK_SECRET=webhook,
            RAZORPAY_KEY_SECRET=key_secret,
            GATE_FEE_INR=199,
        ),
    )


def test_gate_fee_is_199_inr():
    assert settings.GATE_FEE_INR == 199
    assert payments_service.gate_fee_paise() == 19900


def test_webhook_signature_rejects_tampered_body(monkeypatch):
    _patch_secrets(monkeypatch, webhook="whsec_test")
    body = json.dumps({"event": "payment.captured"}).encode()
    good_sig = hmac.new(b"whsec_test", body, hashlib.sha256).hexdigest()

    assert payments_service.verify_webhook_signature(raw_body=body, signature=good_sig) is True
    assert payments_service.verify_webhook_signature(raw_body=body + b"x", signature=good_sig) is False
    assert payments_service.verify_webhook_signature(raw_body=body, signature="deadbeef") is False


def test_webhook_signature_false_without_secret(monkeypatch):
    _patch_secrets(monkeypatch, webhook="")
    assert payments_service.verify_webhook_signature(raw_body=b"{}", signature="anything") is False


def test_payment_signature_verification(monkeypatch):
    _patch_secrets(monkeypatch, key_secret="rzp_secret")
    order_id, payment_id = "order_ABC", "pay_XYZ"
    body = f"{order_id}|{payment_id}".encode()
    sig = hmac.new(b"rzp_secret", body, hashlib.sha256).hexdigest()
    assert payments_service.verify_payment_signature(
        order_id=order_id, payment_id=payment_id, signature=sig
    ) is True
    assert payments_service.verify_payment_signature(
        order_id=order_id, payment_id=payment_id, signature="bad"
    ) is False


async def test_mark_paid_flips_submission_and_is_idempotent():
    order_id = f"order_{uuid.uuid4().hex[:12]}"
    startup_id = uuid.uuid4()
    submission_id = uuid.uuid4()

    async with async_session_maker() as session:
        session.add(
            Submission(
                id=submission_id,
                startup_id=startup_id,
                founder_id=uuid.uuid4(),
                identity_id=uuid.uuid4(),
                state="QUEUED",
                paid=False,
            )
        )
        session.add(
            Payment(
                submission_id=submission_id,
                founder_id=uuid.uuid4(),
                amount_inr=199,
                provider_order_id=order_id,
                status="CREATED",
            )
        )
        await session.commit()

    async with async_session_maker() as session:
        assert await _mark_paid(session, order_id=order_id, payment_id="pay_1") is True
    async with async_session_maker() as session:
        # Idempotent replay returns True without error.
        assert await _mark_paid(session, order_id=order_id, payment_id="pay_1") is True

    async with async_session_maker() as session:
        sub = (
            await session.execute(select(Submission).where(Submission.id == submission_id))
        ).scalar_one()
        assert sub.paid is True
        payment = (
            await session.execute(select(Payment).where(Payment.provider_order_id == order_id))
        ).scalar_one()
        assert payment.status == "PAID"
        assert payment.provider_payment_id == "pay_1"
