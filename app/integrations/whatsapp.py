"""WhatsApp OTP integration (Hardening Rule 8 — mandatory secondary channel).

Indian email deliverability is unreliable, so WhatsApp OTP is required for
founders. Env gate:
- ``WHATSAPP_ENABLED=false`` (dev): the OTP is written to the local outbox
  (``/tmp/undiscovered-outbox/``, shared with the email relay) and logged so
  reviewers can read it — no message is sent.
- ``WHATSAPP_ENABLED=true``: sends via the configured provider (Gupshup /
  MSG91 / Twilio-style) over httpx.

The function never raises; a transient provider failure returns False so the
caller can fall back to email OTP and surface a retry.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from pathlib import Path

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

_OUTBOX_DIR = Path(os.environ.get("EMAIL_RELAY_OUTBOX", "/tmp/undiscovered-outbox"))


def _write_outbox(to_number: str, body: str) -> None:
    try:
        _OUTBOX_DIR.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
        (_OUTBOX_DIR / f"whatsapp-{ts}.txt").write_text(
            f"TO: {to_number}\nCHANNEL: whatsapp\n\n{body}\n", encoding="utf-8"
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("whatsapp outbox write failed: %s", exc)


async def send_otp(*, to_number: str, code: str) -> bool:
    """Send (or stub) a mobile OTP. Returns True on success.

    Channel priority: Twilio SMS (when ``TWILIO_ENABLED``) → WhatsApp/Gupshup
    (when ``WHATSAPP_ENABLED``) → local outbox stub.
    """
    body = f"Your Undiscovered verification code is {code}. It expires in 10 minutes."

    # Twilio SMS takes priority when configured (Rule 8 mobile channel).
    if settings.TWILIO_ENABLED:
        from app.integrations import sms

        return await sms.send_sms(to_number=to_number, body=body)

    if not settings.WHATSAPP_ENABLED:
        _write_outbox(to_number, body)
        logger.info("whatsapp OTP (stub) → %s", to_number)
        return True

    if not (settings.WHATSAPP_API_KEY and settings.WHATSAPP_SOURCE):
        logger.error("WHATSAPP_ENABLED but provider not configured")
        return False

    try:
        # Gupshup-style send. Adjust per the contracted provider's contract.
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                "https://api.gupshup.io/wa/api/v1/msg",
                headers={"apikey": settings.WHATSAPP_API_KEY},
                data={
                    "channel": "whatsapp",
                    "source": settings.WHATSAPP_SOURCE,
                    "destination": to_number,
                    "message": body,
                },
            )
        if resp.status_code >= 400:
            logger.warning("whatsapp provider returned %s: %s", resp.status_code, resp.text[:200])
            return False
        return True
    except Exception:  # noqa: BLE001
        logger.exception("whatsapp send failed")
        return False
