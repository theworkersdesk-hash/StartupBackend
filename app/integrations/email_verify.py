"""Email deliverability pre-check (Hardening Rule 8).

On founder signup we reject ``invalid`` / ``catch-all`` / ``disposable``
addresses before creating the account. Env gate:
- ``EMAIL_VERIFY_ENABLED=false`` (dev): returns ``unknown`` / deliverable so
  signup isn't blocked locally.
- ``EMAIL_VERIFY_ENABLED=true``: calls ZeroBounce (default) and maps its
  verdict.

Returns a structured result the signup path can store in ``user_email_state``
(``mx_valid``, ``deliverability_score``).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

# Statuses we refuse for the founder role.
_REJECT_STATUSES = {"invalid", "catch-all", "catch_all", "disposable", "spamtrap", "abuse"}


@dataclass
class DeliverabilityResult:
    status: str           # provider status string ("valid", "invalid", ...)
    mx_valid: bool
    deliverable: bool     # False → block signup


async def check_deliverability(email: str) -> DeliverabilityResult:
    if not settings.EMAIL_VERIFY_ENABLED:
        return DeliverabilityResult(status="unknown", mx_valid=True, deliverable=True)
    if not settings.EMAIL_VERIFY_API_KEY:
        logger.warning("EMAIL_VERIFY_ENABLED but no API key; accepting (fail-open).")
        return DeliverabilityResult(status="unknown", mx_valid=True, deliverable=True)

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                "https://api.zerobounce.net/v2/validate",
                params={"api_key": settings.EMAIL_VERIFY_API_KEY, "email": email},
            )
        if resp.status_code >= 400:
            logger.warning("zerobounce returned %s", resp.status_code)
            return DeliverabilityResult(status="unknown", mx_valid=True, deliverable=True)
        data = resp.json()
        status = str(data.get("status", "unknown")).lower()
        mx_found = bool(data.get("mx_found", True))
        deliverable = status not in _REJECT_STATUSES and mx_found
        return DeliverabilityResult(status=status, mx_valid=mx_found, deliverable=deliverable)
    except Exception:  # noqa: BLE001 — fail open so a provider outage can't block all signups
        logger.exception("email deliverability check failed")
        return DeliverabilityResult(status="unknown", mx_valid=True, deliverable=True)
