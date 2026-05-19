"""Connections router — V5 direct-email relay (PLAN_V5 §3 + Hardening Rule 6).

V4's double opt-in is *removed*. Every investor click sends a relayed email to
the founder; founder's address is never returned in any API response. The
founder reveals their email only by replying (Reply-To header).

Rate limits:
- 3/day per investor                       (PLAN_V5 §4)
- 21/week per investor (rolling 7d)
- 1 per (investor_id, startup_id) per 30 days
- 50 ≤ message length ≤ 500
- Investor must be ACTIVE (admin-approved)
- Target startup must be PUBLISHED
"""
from __future__ import annotations

import uuid
from datetime import datetime, time, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_session
from app.dependencies import get_current_active_investor, get_current_user
from app.lib.crypto import decrypt_pii
from app.models import (
    ConnectionRequest,
    ConnectionState,
    InvestorProfile,
    Startup,
    StartupState,
    User,
)
from app.schemas import ConnectionOut, ConnectionRateInfo, InterestRequest
from app.services import redis_cache
from app.services.email_relay import send_interest_email

router = APIRouter(prefix="/connections", tags=["connections"])

_DAILY_LIMIT = 3
_WEEKLY_LIMIT = 21
_SAME_STARTUP_COOLDOWN_DAYS = 30


async def _interest_rate_info(session: AsyncSession, investor_id: uuid.UUID) -> ConnectionRateInfo:
    now = datetime.now(timezone.utc)
    today_start = datetime.combine(now.date(), time.min).replace(tzinfo=timezone.utc)
    week_start = now - timedelta(days=7)

    daily = (
        await session.execute(
            select(func.count())
            .select_from(ConnectionRequest)
            .where(
                ConnectionRequest.investor_id == investor_id,
                ConnectionRequest.created_at >= today_start,
            )
        )
    ).scalar_one()
    weekly = (
        await session.execute(
            select(func.count())
            .select_from(ConnectionRequest)
            .where(
                ConnectionRequest.investor_id == investor_id,
                ConnectionRequest.created_at >= week_start,
            )
        )
    ).scalar_one()
    return ConnectionRateInfo(
        daily_used=daily,
        daily_limit=_DAILY_LIMIT,
        daily_remaining=max(0, _DAILY_LIMIT - daily),
        weekly_used=weekly,
        weekly_limit=_WEEKLY_LIMIT,
        weekly_remaining=max(0, _WEEKLY_LIMIT - weekly),
    )


@router.get("/rate-limit", response_model=ConnectionRateInfo)
async def get_rate_info(
    investor: User = Depends(get_current_active_investor),
    session: AsyncSession = Depends(get_session),
) -> ConnectionRateInfo:
    return await _interest_rate_info(session, investor.id)


@router.post("/interested", response_model=ConnectionOut, status_code=status.HTTP_201_CREATED)
async def express_interest(
    req: InterestRequest,
    investor: User = Depends(get_current_active_investor),
    session: AsyncSession = Depends(get_session),
) -> ConnectionRequest:
    now = datetime.now(timezone.utc)
    info = await _interest_rate_info(session, investor.id)

    if info.daily_remaining <= 0:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Daily limit reached ({_DAILY_LIMIT} interests/day).",
        )
    if info.weekly_remaining <= 0:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Weekly limit reached ({_WEEKLY_LIMIT} interests/week).",
        )

    startup = (
        await session.execute(
            select(Startup).where(
                Startup.id == req.startup_id,
                Startup.state == StartupState.PUBLISHED,
            )
        )
    ).scalar_one_or_none()
    if startup is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Startup not found or not published")

    # Same-startup 30d cooldown (UND-101).
    cooldown_floor = now - timedelta(days=_SAME_STARTUP_COOLDOWN_DAYS)
    prior = (
        await session.execute(
            select(ConnectionRequest).where(
                ConnectionRequest.investor_id == investor.id,
                ConnectionRequest.startup_id == req.startup_id,
                ConnectionRequest.created_at >= cooldown_floor,
            )
        )
    ).scalar_one_or_none()
    if prior is not None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="You already messaged this startup in the last 30 days.",
        )

    investor_profile = (
        await session.execute(
            select(InvestorProfile).where(InvestorProfile.user_id == investor.id)
        )
    ).scalar_one_or_none()
    if investor_profile is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Investor profile missing")

    # Pre-create the row so the email carries a stable connection-request id.
    conn = ConnectionRequest(
        investor_id=investor.id,
        startup_id=req.startup_id,
        founder_id=startup.founder_id,
        state=ConnectionState.EMAIL_SENT,
        message=req.message,
        cooldown_until=now + timedelta(days=_SAME_STARTUP_COOLDOWN_DAYS),
    )
    session.add(conn)
    await session.flush()

    founder = (await session.execute(select(User).where(User.id == startup.founder_id))).scalar_one()
    founder_email = await decrypt_pii(session, founder.email_encrypted) or "unknown@undiscovered.in"
    investor_email = await decrypt_pii(session, investor.email_encrypted) or "investor@undiscovered.in"

    try:
        dispatch = await send_interest_email(
            founder_email=founder_email,
            investor_email=investor_email,
            investor_name=investor_profile.display_name,
            investor_firm=investor_profile.firm_name,
            investor_linkedin=investor_profile.linkedin_url,
            investor_message=req.message,
            startup_name=startup.name,
            startup_slug=startup.slug,
            connection_request_id=conn.id,
            founder_response_rate=(
                float(investor_profile.response_rate_lifetime)
                if investor_profile.response_rate_lifetime is not None
                else None
            ),
        )
        conn.email_dispatched_at = dispatch.dispatched_at
        conn.email_delivered_at = dispatch.delivered_at
        conn.email_provider_id = dispatch.provider_id
        investor_profile.total_interests_sent += 1
    except Exception:
        conn.state = ConnectionState.EMAIL_FAILED
        await session.commit()
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Email relay failed. Please try again shortly.",
        )

    await session.commit()
    await session.refresh(conn)
    # Counters on the investor's public profile just changed (total_interests_sent).
    await redis_cache.invalidate_investor_public(str(investor.id))
    return conn


@router.post("/{connection_id}/flag-spam", status_code=status.HTTP_200_OK)
async def flag_spam(
    connection_id: uuid.UUID,
    founder: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Founder marks an interest as spam — increments the investor's flag count
    and moves the row to FLAGGED_SPAM. Surfaces to admin moderation queue.
    """
    conn = (
        await session.execute(
            select(ConnectionRequest).where(ConnectionRequest.id == connection_id)
        )
    ).scalar_one_or_none()
    if conn is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Connection not found")
    if conn.founder_id != founder.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")

    conn.state = ConnectionState.FLAGGED_SPAM
    profile = (
        await session.execute(
            select(InvestorProfile).where(InvestorProfile.user_id == conn.investor_id)
        )
    ).scalar_one_or_none()
    if profile is not None:
        profile.spam_flags_received += 1

    await session.commit()
    await redis_cache.invalidate_investor_public(str(conn.investor_id))
    return {"state": conn.state.value}
