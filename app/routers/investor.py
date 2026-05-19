"""Investor-private endpoints — history, profile, public investor profile.

V5: investors NEVER see founder PII. The history endpoint returns their own
sent interests with current state pills (EMAIL_SENT / RESPONDED / NO_RESPONSE /
FLAGGED_SPAM). No founder email or name appears in any of these responses.
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_session
from app.dependencies import get_current_active_investor, get_current_user
from app.lib.crypto import decrypt_pii
from app.models import (
    ConnectionRequest,
    InvestorProfile,
    Startup,
    User,
)
from app.schemas import (
    InvestorHistoryItem,
    InvestorProfileResp,
    PublicInvestorProfile,
)
from app.services import redis_cache

router = APIRouter(prefix="/investor", tags=["investor"])

# Public investor profile is read by founders deciding whether to reply.
# Counters (`total_interests_sent`, response rates) update at most once
# per investor-action, so a 5-minute window is fine.
_INVESTOR_PUBLIC_TTL_SECONDS = 5 * 60


@router.get("/me", response_model=InvestorProfileResp)
async def get_me(
    investor: User = Depends(get_current_active_investor),
    session: AsyncSession = Depends(get_session),
) -> InvestorProfileResp:
    profile = (
        await session.execute(
            select(InvestorProfile).where(InvestorProfile.user_id == investor.id)
        )
    ).scalar_one_or_none()
    if profile is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Investor profile missing")

    full_name = await decrypt_pii(session, investor.full_name_encrypted)
    email = await decrypt_pii(session, investor.email_encrypted)
    return InvestorProfileResp(
        user_id=investor.id,
        full_name=full_name,
        email=email,
        display_name=profile.display_name,
        firm_name=profile.firm_name,
        firm_url=profile.firm_url,
        linkedin_url=profile.linkedin_url,
        bio=profile.bio,
        total_interests_sent=profile.total_interests_sent,
        total_responses_received=profile.total_responses_received,
        response_rate_lifetime=(
            float(profile.response_rate_lifetime)
            if profile.response_rate_lifetime is not None
            else None
        ),
        response_rate_30d=(
            float(profile.response_rate_30d)
            if profile.response_rate_30d is not None
            else None
        ),
    )


@router.get("/history", response_model=list[InvestorHistoryItem])
async def get_history(
    investor: User = Depends(get_current_active_investor),
    session: AsyncSession = Depends(get_session),
    limit: int = 50,
    offset: int = 0,
) -> list[InvestorHistoryItem]:
    rows = (
        await session.execute(
            select(ConnectionRequest, Startup)
            .join(Startup, Startup.id == ConnectionRequest.startup_id)
            .where(ConnectionRequest.investor_id == investor.id)
            .order_by(desc(ConnectionRequest.created_at))
            .offset(offset)
            .limit(limit)
        )
    ).all()
    return [
        InvestorHistoryItem(
            connection_id=conn.id,
            startup_id=conn.startup_id,
            startup_name=startup.name,
            startup_slug=startup.slug,
            state=conn.state,
            message=conn.message,
            created_at=conn.created_at,
            email_dispatched_at=conn.email_dispatched_at,
            responded_at=conn.responded_at,
        )
        for conn, startup in rows
    ]


@router.get("/{user_id}/public", response_model=PublicInvestorProfile)
async def get_public_investor(
    user_id: uuid.UUID,
    _viewer: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> PublicInvestorProfile:
    """Returned to founders considering whether to reply.

    Includes the public Founder Response Rate metric (PLAN_V5 §6).
    """
    cache_key = redis_cache.key_investor_public(str(user_id))

    async def _load() -> dict | None:
        profile = (
            await session.execute(
                select(InvestorProfile).where(InvestorProfile.user_id == user_id)
            )
        ).scalar_one_or_none()
        if profile is None:
            return None
        return PublicInvestorProfile(
            user_id=profile.user_id,
            display_name=profile.display_name,
            firm_name=profile.firm_name,
            firm_url=profile.firm_url,
            linkedin_url=profile.linkedin_url,
            bio=profile.bio,
            total_interests_sent=profile.total_interests_sent,
            response_rate_lifetime=(
                float(profile.response_rate_lifetime)
                if profile.response_rate_lifetime is not None
                else None
            ),
            response_rate_30d=(
                float(profile.response_rate_30d)
                if profile.response_rate_30d is not None
                else None
            ),
        ).model_dump(mode="json")

    payload = await redis_cache.cache_aside(cache_key, _INVESTOR_PUBLIC_TTL_SECONDS, _load)
    if payload is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Investor not found")
    return PublicInvestorProfile.model_validate(payload)
