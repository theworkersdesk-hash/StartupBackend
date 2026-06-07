"""Payment gateway integration — Razorpay (Founders Club ₹199 gate fee).

India-first, so Razorpay. We talk to Razorpay's REST API directly with httpx
(already a dependency) + stdlib HMAC — no extra SDK.

Two env-gated paths, mirroring the rest of the codebase (SMTP, R2, KYC):

- ``PAYMENTS_ENABLED=false`` (dev): no gateway. Submissions are auto-marked
  ``paid`` at creation; ``create_order`` raises so callers know not to charge.
- ``PAYMENTS_ENABLED=true``: ``create_order`` opens a Razorpay order; the
  browser completes Checkout; Razorpay calls our webhook; we verify the
  HMAC-SHA256 signature and flip ``submission.paid``.

The webhook signature check is the security boundary — never trust a webhook
body without verifying ``X-Razorpay-Signature`` against the webhook secret.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
from typing import Any

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

_RAZORPAY_ORDERS_URL = "https://api.razorpay.com/v1/orders"


class PaymentConfigError(RuntimeError):
    """Raised when a charge is attempted but the gateway isn't configured."""


def gate_fee_paise() -> int:
    """Razorpay works in the smallest currency unit (paise)."""
    return settings.GATE_FEE_INR * 100


async def create_order(*, receipt: str) -> dict[str, Any]:
    """Create a Razorpay order for the gate fee. Returns the order payload.

    `receipt` is our correlation id (the submission id). Raises
    PaymentConfigError if the gateway isn't enabled/configured.
    """
    if not settings.PAYMENTS_ENABLED:
        raise PaymentConfigError("PAYMENTS_ENABLED is false; no charge required in this environment.")
    if not (settings.RAZORPAY_KEY_ID and settings.RAZORPAY_KEY_SECRET):
        raise PaymentConfigError("Razorpay keys are not configured.")

    payload = {
        "amount": gate_fee_paise(),
        "currency": "INR",
        "receipt": receipt,
        "payment_capture": 1,
        "notes": {"product": "founders_club_submission"},
    }
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(
            _RAZORPAY_ORDERS_URL,
            json=payload,
            auth=(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET),
        )
    if resp.status_code >= 400:
        logger.error("razorpay order create failed: %s %s", resp.status_code, resp.text[:300])
        raise PaymentConfigError(f"Razorpay order creation failed ({resp.status_code}).")
    return resp.json()


def verify_webhook_signature(*, raw_body: bytes, signature: str) -> bool:
    """Verify Razorpay's ``X-Razorpay-Signature`` header (HMAC-SHA256).

    Returns False on any mismatch or missing secret. Uses a constant-time
    comparison to avoid timing leaks.
    """
    secret = settings.RAZORPAY_WEBHOOK_SECRET
    if not secret or not signature:
        return False
    expected = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def verify_payment_signature(*, order_id: str, payment_id: str, signature: str) -> bool:
    """Verify the client-side Checkout handler signature (order_id|payment_id).

    Razorpay signs ``{order_id}|{payment_id}`` with the key secret and returns
    it as ``razorpay_signature`` to the browser. Verifying it server-side lets
    us confirm a success callback without waiting for the webhook.
    """
    secret = settings.RAZORPAY_KEY_SECRET
    if not secret or not signature:
        return False
    body = f"{order_id}|{payment_id}".encode()
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)
