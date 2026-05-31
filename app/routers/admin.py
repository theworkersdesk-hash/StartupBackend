"""Admin router: KYC queue, investor approvals, cost dashboard."""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_session
from app.dependencies import get_current_admin
from app.models import (
    AdminReviewQueue,
    CostLedger,
    InvestorProfile,
    Submission,
    User,
    UserRole,
    UserState,
)

router = APIRouter(prefix="/admin", tags=["admin"])


@router.get("/kyc-queue")
async def get_kyc_queue(
    _admin: User = Depends(get_current_admin),
    session: AsyncSession = Depends(get_session),
) -> dict:
    result = await session.execute(
        select(Submission).where(Submission.state == "VALIDATING")
    )
    submissions = result.scalars().all()

    rows = []
    for s in submissions:
        rows.append({
            "id": str(s.id),
            "startup_id": str(s.startup_id),
            "submitted": s.submitted_at.isoformat() if s.submitted_at else None,
            "state": s.state,
        })
    return {"results": rows}


@router.post("/kyc/{submission_id}/approve")
async def approve_kyc(
    submission_id: uuid.UUID,
    _admin: User = Depends(get_current_admin),
    session: AsyncSession = Depends(get_session),
) -> dict:
    result = await session.execute(select(Submission).where(Submission.id == submission_id))
    sub = result.scalar_one_or_none()
    if sub is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Submission not found")
    sub.state = "PROCESSING"
    await session.commit()
    return {"message": "KYC approved", "new_state": "PROCESSING"}


@router.get("/investors")
async def get_investors(
    pending_only: bool = False,
    _admin: User = Depends(get_current_admin),
    session: AsyncSession = Depends(get_session),
) -> dict:
    stmt = select(User, InvestorProfile).join(
        InvestorProfile, InvestorProfile.user_id == User.id
    ).where(User.role == UserRole.INVESTOR)
    if pending_only:
        stmt = stmt.where(User.state == UserState.PENDING_ADMIN_APPROVAL)

    rows_result = await session.execute(stmt)
    rows = rows_result.all()

    results = [
        {
            "user_id": str(user.id),
            "display_name": profile.display_name,
            "firm_name": profile.firm_name,
            "linkedin_url": profile.linkedin_url,
            "state": user.state.value,
        }
        for user, profile in rows
    ]
    return {"results": results}


@router.post("/investors/{user_id}/approve")
async def approve_investor(
    user_id: uuid.UUID,
    _admin: User = Depends(get_current_admin),
    session: AsyncSession = Depends(get_session),
) -> dict:
    result = await session.execute(
        select(User).where(User.id == user_id, User.role == UserRole.INVESTOR)
    )
    user = result.scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Investor not found")
    user.state = UserState.ACTIVE
    await session.commit()
    return {"message": "Investor approved", "user_id": str(user_id)}


@router.get("/founders")
async def get_founders(
    pending_only: bool = True,
    _admin: User = Depends(get_current_admin),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """List founder accounts, optionally restricted to those still gated
    behind admin activation. Used by the admin "Founder Activation" queue."""
    stmt = select(User).where(User.role == UserRole.FOUNDER)
    if pending_only:
        stmt = stmt.where(
            User.state.in_([
                UserState.PENDING_EMAIL,
                UserState.PENDING_WHATSAPP,
                UserState.PENDING_KYC,
                UserState.PENDING_ADMIN_APPROVAL,
            ])
        )
    stmt = stmt.order_by(User.created_at.desc()).limit(200)
    users = (await session.execute(stmt)).scalars().all()
    return {
        "results": [
            {
                "user_id": str(u.id),
                "username": u.username,
                "state": u.state.value,
                "created_at": u.created_at.isoformat() if u.created_at else None,
            }
            for u in users
        ]
    }


@router.post("/founders/{user_id}/activate")
async def activate_founder(
    user_id: uuid.UUID,
    _admin: User = Depends(get_current_admin),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Mark a founder account ACTIVE. Admin must verify upstream gates (email,
    WhatsApp, KYC) are satisfied; this endpoint trusts the admin's judgment."""
    user = (
        await session.execute(
            select(User).where(User.id == user_id, User.role == UserRole.FOUNDER)
        )
    ).scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Founder not found")
    if user.state == UserState.ACTIVE:
        return {"user_id": str(user.id), "state": user.state.value}
    user.state = UserState.ACTIVE
    await session.commit()
    return {"user_id": str(user.id), "state": user.state.value}


@router.get("/costs")
async def get_costs(
    _admin: User = Depends(get_current_admin),
    session: AsyncSession = Depends(get_session),
) -> dict:
    result = await session.execute(select(CostLedger).order_by(CostLedger.created_at.desc()).limit(100))
    rows = result.scalars().all()
    return {
        "results": [
            {
                "id": str(r.id),
                "submission_id": str(r.submission_id) if r.submission_id else None,
                "stage": r.stage,
                "model": r.model,
                "tokens_in": r.tokens_in,
                "tokens_out": r.tokens_out,
                "cost_usd": float(r.cost_usd),
                "created_at": r.created_at.isoformat(),
            }
            for r in rows
        ]
    }


@router.get("/moderation")
async def get_moderation_queue(
    target_type: str | None = None,
    _admin: User = Depends(get_current_admin),
    session: AsyncSession = Depends(get_session),
) -> dict:
    stmt = select(AdminReviewQueue).where(AdminReviewQueue.state == "PENDING")
    if target_type:
        stmt = stmt.where(AdminReviewQueue.target_type == target_type)
    items = (await session.execute(stmt.order_by(AdminReviewQueue.created_at.asc()))).scalars().all()
    return {
        "results": [
            {
                "id": str(i.id),
                "target_type": i.target_type,
                "target_id": str(i.target_id),
                "notes": i.notes,
                "created_at": i.created_at.isoformat(),
            }
            for i in items
        ]
    }


@router.post("/moderation/{queue_id}/resolve")
async def resolve_moderation(
    queue_id: uuid.UUID,
    decision: str,  # 'approve' | 'reject' | 'override'
    notes: str | None = None,
    admin: User = Depends(get_current_admin),
    session: AsyncSession = Depends(get_session),
) -> dict:
    item = (
        await session.execute(select(AdminReviewQueue).where(AdminReviewQueue.id == queue_id))
    ).scalar_one_or_none()
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Queue item not found")
    if item.state != "PENDING":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Already resolved")
    if decision not in ("approve", "reject", "override"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="decision must be approve|reject|override",
        )
    from datetime import datetime, timezone
    item.state = decision.upper()
    item.reviewer_id = admin.id
    item.reviewed_at = datetime.now(timezone.utc)
    if notes:
        item.notes = ((item.notes or "") + "\n--- admin note ---\n" + notes).strip()
    await session.commit()
    return {"id": str(item.id), "state": item.state}


@router.post("/bucket-review/{queue_id}/reclassify")
async def admin_reclassify_bucket(
    queue_id: uuid.UUID,
    new_bucket: str,
    admin: User = Depends(get_current_admin),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """UND-107: admin overrides a low-confidence bucket classification."""
    from app.lib.buckets import normalize_bucket
    from app.models import Startup
    from datetime import datetime, timezone

    item = (
        await session.execute(
            select(AdminReviewQueue).where(
                AdminReviewQueue.id == queue_id,
                AdminReviewQueue.target_type == "bucket_classification",
            )
        )
    ).scalar_one_or_none()
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Bucket review item not found")
    startup = (
        await session.execute(select(Startup).where(Startup.id == item.target_id))
    ).scalar_one_or_none()
    if startup is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Startup not found")

    startup.primary_bucket = normalize_bucket(new_bucket)
    startup.bucket_overridden_by_user = False  # admin override, not founder
    item.state = "RESOLVED"
    item.reviewer_id = admin.id
    item.reviewed_at = datetime.now(timezone.utc)
    await session.commit()
    from app.services import feed_cache as _feed_cache
    from app.services import redis_cache as _redis_cache
    await _feed_cache.invalidate(startup.id)
    await _redis_cache.invalidate_feed_listings()
    if startup.slug:
        await _redis_cache.invalidate_startup(startup.slug)
    return {"startup_id": str(startup.id), "primary_bucket": startup.primary_bucket}


@router.get("/cost-summary")
async def get_cost_summary(
    days: int = 30,
    _admin: User = Depends(get_current_admin),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """UND-046 + UND-087: aggregate cost by stage for the dashboard."""
    from datetime import datetime, timedelta, timezone
    from sqlalchemy import func as _f
    since = datetime.now(timezone.utc) - timedelta(days=days)
    rows = (
        await session.execute(
            select(
                CostLedger.stage,
                _f.sum(CostLedger.tokens_in),
                _f.sum(CostLedger.tokens_out),
                _f.sum(CostLedger.cost_usd),
                _f.count(),
            )
            .where(CostLedger.created_at >= since)
            .group_by(CostLedger.stage)
        )
    ).all()
    total = sum(float(r[3] or 0) for r in rows)
    monthly_budget = 500.0  # configurable; alert at 80%
    alert = total >= monthly_budget * 0.80
    return {
        "window_days": days,
        "monthly_budget_usd": monthly_budget,
        "total_usd": total,
        "alert_threshold_hit": alert,
        "by_stage": [
            {
                "stage": stage,
                "tokens_in": int(tin or 0),
                "tokens_out": int(tout or 0),
                "cost_usd": float(cost or 0),
                "calls": int(count or 0),
            }
            for stage, tin, tout, cost, count in rows
        ],
    }
