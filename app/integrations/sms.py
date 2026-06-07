"""SMS integration — Twilio (Hardening Rule 8 mobile OTP channel).

Sends OTP / transactional SMS via the Twilio REST API over httpx (no SDK
dependency). Env gate:

- ``TWILIO_ENABLED=false`` (dev): the message is written to the local outbox
  (``/tmp/undiscovered-outbox/``, shared with the email + WhatsApp stubs) and
  logged so reviewers can read it — nothing is sent.
- ``TWILIO_ENABLED=true``: POSTs to Twilio's Messages endpoint with HTTP Basic
  auth (AccountSid : AuthToken).

``send_sms`` never raises; a transient failure returns ``False`` so the caller
can surface a retry / fall back to another channel.
"""
from __future__ import annotations

import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

_OUTBOX_DIR = Path(os.environ.get("EMAIL_RELAY_OUTBOX", "/tmp/undiscovered-outbox"))
_TWILIO_BASE = "https://api.twilio.com/2010-04-01"


def to_e164(raw: str, default_cc: str | None = None) -> str:
    """Best-effort E.164 normalisation.

    +91XXXXXXXXXX stays as-is; 00911234… → +911234…; a bare 10-digit national
    number gets the default country code (``SMS_DEFAULT_COUNTRY_CODE``, +91).
    """
    cc = (default_cc or settings.SMS_DEFAULT_COUNTRY_CODE or "+91").strip()
    s = raw.strip()
    if s.startswith("+"):
        digits = "+" + re.sub(r"\D", "", s[1:])
        return digits
    digits = re.sub(r"\D", "", s)
    if digits.startswith("00"):
        return "+" + digits[2:]
    # Strip a single national trunk-prefix 0 (e.g. 0 98765 43210 → 9876543210).
    if digits.startswith("0") and len(digits) == 11:
        digits = digits[1:]
    # National 10-digit (e.g. Indian mobile) → prepend the default country code.
    if len(digits) == 10:
        return cc + digits
    # 91XXXXXXXXXX (≥11 digits) → assume already includes the country code.
    if len(digits) >= 11:
        return "+" + digits
    return cc + digits


def _write_outbox(to_number: str, body: str) -> None:
    try:
        _OUTBOX_DIR.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
        (_OUTBOX_DIR / f"sms-{ts}.txt").write_text(
            f"TO: {to_number}\nCHANNEL: sms (twilio)\n\n{body}\n", encoding="utf-8"
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("sms outbox write failed: %s", exc)


async def send_sms(*, to_number: str, body: str) -> bool:
    """Send (or stub) a transactional SMS. Returns True on success."""
    to = to_e164(to_number)

    if not settings.TWILIO_ENABLED:
        _write_outbox(to, body)
        logger.info("twilio SMS (stub) → %s", to)
        return True

    if not (settings.TWILIO_ACCOUNT_SID and settings.TWILIO_AUTH_TOKEN and settings.TWILIO_FROM):
        logger.error("TWILIO_ENABLED but credentials are not fully configured")
        return False

    url = f"{_TWILIO_BASE}/Accounts/{settings.TWILIO_ACCOUNT_SID}/Messages.json"
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                url,
                auth=(settings.TWILIO_ACCOUNT_SID, settings.TWILIO_AUTH_TOKEN),
                data={"From": settings.TWILIO_FROM, "To": to, "Body": body},
            )
        if resp.status_code >= 400:
            logger.warning("twilio returned %s: %s", resp.status_code, resp.text[:300])
            return False
        return True
    except Exception:  # noqa: BLE001
        logger.exception("twilio send failed")
        return False
