"""Identity verification router. Rule 1: ownership-verified KYC, 2 tries per 90 days."""
from __future__ import annotations

import hmac
import json
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_session
from app.dependencies import get_current_founder
from app.lib.crypto import encrypt_pii, rate_limit_hash
from app.models import FounderIdentity, IdType, Submission, User, UserState
from app.schemas import IdentityVerifyReq, OtpConfirmReq
from app.services import redis_cache

router = APIRouter(prefix="/identity", tags=["identity"])

# OTP challenge state lives in Redis with a 10-minute TTL. Replaced an
# in-process dict so that:
# - challenges survive an api reload (uvicorn --reload + dev edits)
# - the api can scale to >1 replica without partitioning OTPs
# - expiry is enforced by Redis TTL, not by us hand-rolling a sweep
_OTP_TTL_SECONDS = 10 * 60


@router.post("/verify")
async def verify_identity(
    req: IdentityVerifyReq,
    founder: User = Depends(get_current_founder),
    session: AsyncSession = Depends(get_session),
) -> dict:
    # Rule 1: ownership-verified, not ID-existence. The KYC provider returns
    # the *registered signatory* (PAN + mobile); the rate-limit hash binds to
    # that verified owner PAN so switching ID types can't reset the cap. In
    # dev (KYC_ENABLED=false) we keep the founder-supplied PAN and the
    # deterministic stub so the flow stays exercisable.
    from app.integrations import kyc as kyc_integration

    kyc_result = await kyc_integration.verify_identity(
        id_type=req.id_type.value, id_value=req.id_value
    )
    registered_mobile = None
    if settings.KYC_ENABLED:
        if not kyc_result.verified:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Could not verify ownership of this entity ID.",
            )
        pan = kyc_result.authorized_signatory_pan or req.authorized_signatory_pan or "UNKNOWN_PAN"
        registered_mobile = kyc_result.registered_mobile
    else:
        pan = req.authorized_signatory_pan or "UNKNOWN_PAN"

    r_hash = rate_limit_hash(req.id_type.value, req.id_value, pan)

    # Rule 1: 2 tries per 90 days, bound to (id_type + id_value + pan)
    ninety_days_ago = datetime.now(timezone.utc) - timedelta(days=90)
    identity_ids_result = await session.execute(
        select(FounderIdentity.id).where(FounderIdentity.rate_limit_hash == r_hash)
    )
    identity_ids = identity_ids_result.scalars().all()

    if identity_ids:
        count_result = await session.execute(
            select(func.count())
            .select_from(Submission)
            .where(
                Submission.identity_id.in_(identity_ids),
                Submission.submitted_at >= ninety_days_ago,
            )
        )
        if count_result.scalar_one() >= 2:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Rate limit: 2 identity tries per 90 days.",
            )

    # Production must NOT mint a guessable code without a real KYC provider
    # (that is a KYC bypass). Refuse unless KYC is wired. Dev/test mint a
    # random 6-digit code regardless.
    if settings.is_production and not settings.KYC_ENABLED:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Identity verification is temporarily unavailable.",
        )
    otp_code = f"{secrets.randbelow(1_000_000):06d}"

    # Rule 8: WhatsApp is the mandatory OTP channel. Send to the registered
    # signatory's mobile (best-effort; failure doesn't block the challenge —
    # the founder can retry or use email OTP).
    if registered_mobile:
        from app.integrations import whatsapp

        await whatsapp.send_otp(to_number=registered_mobile, code=otp_code)

    challenge_id = str(uuid.uuid4())
    challenge_payload = {
        "user_id": str(founder.id),
        "id_type": req.id_type.value,
        "id_value": req.id_value,
        "pan": pan,
        "rate_hash": r_hash,
        "otp": otp_code,
    }
    await redis_cache.kv_set_string(
        redis_cache.key_otp_challenge(challenge_id),
        json.dumps(challenge_payload),
        ttl_seconds=_OTP_TTL_SECONDS,
    )
    return {"message": "OTP sent to registered signatory", "challenge_id": challenge_id}


@router.post("/otp/confirm")
async def confirm_otp(
    req: OtpConfirmReq,
    challenge_id: str,
    founder: User = Depends(get_current_founder),
    session: AsyncSession = Depends(get_session),
) -> dict:
    key = redis_cache.key_otp_challenge(challenge_id)
    raw = await redis_cache.kv_get_string(key)
    if raw is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invalid or expired challenge")
    try:
        session_data = json.loads(raw)
    except json.JSONDecodeError:
        await redis_cache.kv_delete(key)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Corrupt challenge payload")

    if session_data.get("user_id") != str(founder.id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invalid or expired challenge")

    if not hmac.compare_digest(str(req.otp_code).strip(), str(session_data["otp"])):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid OTP")

    existing = (
        await session.execute(
            select(FounderIdentity).where(FounderIdentity.user_id == founder.id)
        )
    ).scalar_one_or_none()

    if existing is None:
        id_value_enc = await encrypt_pii(session, session_data["id_value"])
        pan_enc = await encrypt_pii(session, session_data["pan"])

        identity = FounderIdentity(
            user_id=founder.id,
            id_type=IdType(session_data["id_type"]),
            id_value_encrypted=id_value_enc,
            authorized_signatory_pan_encrypted=pan_enc,
            rate_limit_hash=session_data["rate_hash"],
            verified_at=datetime.now(timezone.utc),
            verification_method="kyc_api_otp",
        )
        session.add(identity)

        # Advance founder state past KYC
        founder.state = UserState.PENDING_ADMIN_APPROVAL
        await session.commit()
        await session.refresh(identity)
        identity_id = identity.id
    else:
        identity_id = existing.id

    await redis_cache.kv_delete(key)
    return {"message": "Identity verified successfully", "identity_id": str(identity_id)}
