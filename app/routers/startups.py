"""Startups router — V5 founder signup Steps 3-5 + post-publish updates.

Step 3: POST /startups               (founder fills 8 fields → DRAFT)
Step 4: POST /startups/{id}/classify (LLM classifier; stores bucket)
Step 5: POST /startups/{id}/confirm  (founder review/override → PROFILE_COMPLETE)
"""
from __future__ import annotations

import re
import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_session
from app.dependencies import get_current_founder
from app.lib.buckets import BUCKETS, normalize_bucket
from app.models import Startup, StartupState, User
from app.schemas import (
    BucketConfirmReq,
    BucketOptionsResp,
    FounderSignupStep4,
    StartupClassifyResp,
    StartupDraftResp,
    StartupTractionReq,
)
from app.services import redis_cache
from app.services.bucket_classifier import classify_startup

router = APIRouter(prefix="/startups", tags=["startups"])

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _slugify(name: str) -> str:
    base = _SLUG_RE.sub("-", name.strip().lower()).strip("-") or "startup"
    return f"{base}-{uuid.uuid4().hex[:6]}"


@router.get("/bucket-options", response_model=BucketOptionsResp)
async def list_bucket_options() -> BucketOptionsResp:
    """Returns the canonical 23+OTHER buckets for the signup dropdown.

    Cached in Redis for 24 h — the list is a compile-time constant, but it
    is hit on every signup step 4 render, so even a constant load is worth
    skipping the FastAPI serialization round-trip when warm.
    """
    async def _load() -> dict:
        return {"buckets": list(BUCKETS)}

    payload = await redis_cache.cache_aside(
        redis_cache.key_bucket_options(),
        ttl_seconds=24 * 60 * 60,
        loader=_load,
    )
    return BucketOptionsResp(**payload)


@router.post("", response_model=StartupDraftResp, status_code=status.HTTP_201_CREATED)
async def create_startup_draft(
    req: FounderSignupStep4,
    founder: User = Depends(get_current_founder),
    session: AsyncSession = Depends(get_session),
) -> Startup:
    """V5 Step 3: persist startup details. Founder must already be KYC-verified."""
    existing = (
        await session.execute(
            select(Startup).where(
                Startup.founder_id == founder.id,
                Startup.state.in_((StartupState.DRAFT, StartupState.PROFILE_COMPLETE)),
            )
        )
    ).scalar_one_or_none()

    if existing is not None:
        # Update the existing draft in place.
        for field, value in req.model_dump(exclude_none=False).items():
            setattr(existing, field, value)
        await session.commit()
        await session.refresh(existing)
        return existing

    startup = Startup(
        founder_id=founder.id,
        slug=_slugify(req.name),
        name=req.name,
        tagline=req.tagline,
        description=req.description,
        problem=req.problem,
        solution=req.solution,
        stage=req.stage,
        website=req.website,
        founding_date=req.founding_date,
        state=StartupState.DRAFT,
    )
    session.add(startup)
    await session.commit()
    await session.refresh(startup)
    return startup


@router.post("/{startup_id}/classify", response_model=StartupClassifyResp)
async def classify_startup_route(
    startup_id: uuid.UUID,
    founder: User = Depends(get_current_founder),
    session: AsyncSession = Depends(get_session),
) -> StartupClassifyResp:
    """V5 Step 4: synchronous bucket classification.

    Cost is bounded by `MAX_CLASSIFICATION_USD` ($0.01) via BudgetAllocator.
    """
    startup = (
        await session.execute(
            select(Startup).where(Startup.id == startup_id, Startup.founder_id == founder.id)
        )
    ).scalar_one_or_none()
    if startup is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Startup not found")
    if startup.state not in (StartupState.DRAFT, StartupState.PROFILE_COMPLETE):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot classify in state {startup.state.value}",
        )

    classification = await classify_startup(
        session,
        startup,
        fields={
            "name": startup.name,
            "tagline": startup.tagline,
            "description": startup.description,
            "problem": startup.problem,
            "solution": startup.solution,
            "stage": startup.stage.value if startup.stage else None,
            "website": startup.website,
            "founding_date": str(startup.founding_date) if startup.founding_date else None,
        },
    )
    await session.commit()

    return StartupClassifyResp(
        startup_id=startup.id,
        primary_bucket=classification.primary_bucket,
        secondary_buckets=classification.secondary_buckets,
        confidence=classification.confidence,
        reasoning=classification.reasoning,
        preliminary=classification.confidence < 0.5,
    )


@router.post("/{startup_id}/confirm", response_model=StartupDraftResp)
async def confirm_startup(
    startup_id: uuid.UUID,
    req: BucketConfirmReq,
    founder: User = Depends(get_current_founder),
    session: AsyncSession = Depends(get_session),
) -> Startup:
    """V5 Step 5: founder reviews and (optionally) overrides the bucket.

    Override is authoritative — no further LLM call. Transitions the startup
    from DRAFT to PROFILE_COMPLETE.
    """
    startup = (
        await session.execute(
            select(Startup).where(Startup.id == startup_id, Startup.founder_id == founder.id)
        )
    ).scalar_one_or_none()
    if startup is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Startup not found")
    if startup.state == StartupState.PROFILE_COMPLETE and not req.allow_recomplete:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Startup already PROFILE_COMPLETE",
        )

    if req.override_bucket:
        startup.primary_bucket = normalize_bucket(req.override_bucket)
        startup.bucket_overridden_by_user = True
    if req.secondary_buckets is not None:
        normed = [normalize_bucket(b) for b in req.secondary_buckets if b]
        normed = [b for b in normed if b != startup.primary_bucket][:2]
        startup.secondary_buckets = normed or None

    if startup.primary_bucket is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Run /classify before /confirm or pass override_bucket.",
        )

    startup.state = StartupState.PROFILE_COMPLETE
    await session.commit()
    await session.refresh(startup)
    return startup


@router.get("/mine", response_model=list[StartupDraftResp])
async def list_my_startups(
    founder: User = Depends(get_current_founder),
    session: AsyncSession = Depends(get_session),
) -> list[Startup]:
    rows = (
        await session.execute(
            select(Startup).where(Startup.founder_id == founder.id).order_by(Startup.created_at.desc())
        )
    ).scalars().all()
    return list(rows)


@router.post("/{startup_id}/traction")
async def update_traction(
    startup_id: uuid.UUID,
    req: StartupTractionReq,
    founder: User = Depends(get_current_founder),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """UND-077: post-publish revenue/milestone updates."""
    startup = (
        await session.execute(
            select(Startup).where(Startup.id == startup_id, Startup.founder_id == founder.id)
        )
    ).scalar_one_or_none()
    if startup is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Startup not found")
    if startup.state != StartupState.PUBLISHED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Traction updates only allowed on PUBLISHED startups",
        )

    if req.revenue_range is not None:
        startup.revenue_range = req.revenue_range
    if req.milestones is not None:
        startup.milestones = req.milestones
    await session.commit()
    return {"id": str(startup.id), "revenue_range": startup.revenue_range, "milestones": startup.milestones}
