"""KYC integration (Hardening Rule 1 — ownership-verified identity).

Verifies that the founder *owns* the registered entity, not merely that the
ID exists. A real provider (Surepass / Signzy / Karza) returns the registered
authorized signatory + their PAN + registered mobile; we then OTP that mobile.

Env gate (mirrors the rest of the stack):
- ``KYC_ENABLED=false`` (dev): returns a deterministic stub signatory so the
  identity → OTP flow is exercisable end-to-end without a provider account.
- ``KYC_ENABLED=true``: calls the configured provider over httpx.

Never trust a raw ID string. The ``rate_limit_hash`` is bound to the
verified owner PAN this call returns, so switching ID types can't bypass the
2-tries-per-90-days cap.
"""
from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from typing import Optional

import httpx

from app.config import settings

logger = logging.getLogger(__name__)


@dataclass
class KycResult:
    verified: bool
    authorized_signatory_name: Optional[str]
    authorized_signatory_pan: Optional[str]
    registered_mobile: Optional[str]
    raw_provider_ref: Optional[str] = None


def _stub_result(id_type: str, id_value: str) -> KycResult:
    """Deterministic dev signatory derived from the ID (no network)."""
    digest = hashlib.sha256(f"{id_type}:{id_value}".encode()).hexdigest()
    pan = ("ABCDE" + digest[:4].upper() + "F")[:10]
    # Last-4 of a deterministic mobile so dev OTP delivery has a target.
    mobile = "9" + str(int(digest[:9], 16))[:9].rjust(9, "0")
    return KycResult(
        verified=True,
        authorized_signatory_name="Dev Signatory",
        authorized_signatory_pan=pan,
        registered_mobile=mobile,
        raw_provider_ref=f"stub:{digest[:12]}",
    )


async def verify_identity(*, id_type: str, id_value: str) -> KycResult:
    """Resolve the registered signatory for an entity ID.

    On any provider error in production, returns ``verified=False`` (fail
    closed) rather than raising — the caller surfaces a clean 4xx.
    """
    if not settings.KYC_ENABLED:
        return _stub_result(id_type, id_value)
    if not (settings.KYC_API_KEY and settings.KYC_API_BASE):
        logger.error("KYC_ENABLED but provider not configured; failing closed.")
        return KycResult(False, None, None, None)

    # Surepass-style contract. Endpoint paths differ per provider; this matches
    # the common "verify by id" shape. Adjust per the contracted provider.
    endpoint = {
        "DPIIT": "/api/v1/corporate/dpiit",
        "CIN": "/api/v1/corporate/company-details",
        "GSTIN": "/api/v1/corporate/gstin",
        "UDYAM": "/api/v1/corporate/udyam",
    }.get(id_type.upper(), "/api/v1/corporate/company-details")

    try:
        async with httpx.AsyncClient(timeout=20.0, base_url=settings.KYC_API_BASE) as client:
            resp = await client.post(
                endpoint,
                headers={"Authorization": f"Bearer {settings.KYC_API_KEY}"},
                json={"id_number": id_value},
            )
        if resp.status_code >= 400:
            logger.warning("KYC provider %s returned %s", settings.KYC_PROVIDER, resp.status_code)
            return KycResult(False, None, None, None)
        data = resp.json().get("data", {})
        return KycResult(
            verified=bool(data),
            authorized_signatory_name=data.get("signatory_name") or data.get("name"),
            authorized_signatory_pan=data.get("pan"),
            registered_mobile=data.get("mobile") or data.get("registered_mobile"),
            raw_provider_ref=str(data.get("client_id") or data.get("reference") or ""),
        )
    except Exception:  # noqa: BLE001 — fail closed, never crash the request
        logger.exception("KYC provider call failed")
        return KycResult(False, None, None, None)
