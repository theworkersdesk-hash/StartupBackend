"""Feed router. Public discovery surface — V5 anonymous founders.

HARD CONSTRAINT (Hardening Rule 6 + PLAN_V5 §1):
- No founder name, email, identity value, or LinkedIn handle in any response.
- The only founder-side info exposed is a `verified_founder` badge with
  `{id_type, verified_at}`.
- No 0–100 aggregate score (Hardening Rule 2). Tier + per-dimension rubric only.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_session
from app.dependencies import get_optional_user
from app.models import FounderIdentity, Startup, StartupState, User
from app.schemas import (
    PublicStartupDetail,
    PublicStartupSummary,
    VerifiedFounderBadge,
)
from app.services import redis_cache

router = APIRouter(prefix="/feed", tags=["feed"])

# Short TTL by design: the feed is the user-visible discovery surface. We
# already invalidate explicitly on publish/hide/admin reclassify, so 60 s
# is the worst-case staleness when a path forgets to invalidate.
_FEED_TTL_SECONDS = 60
_PROFILE_TTL_SECONDS = 60


async def _badge_for(session: AsyncSession, founder_id) -> VerifiedFounderBadge:
    identity = (
        await session.execute(
            select(FounderIdentity).where(FounderIdentity.user_id == founder_id)
        )
    ).scalar_one_or_none()
    return VerifiedFounderBadge(
        id_type=identity.id_type if identity else None,
        verified_at=identity.verified_at if identity else None,
    )


@router.get("", response_model=list[PublicStartupSummary])
async def get_feed(
    bucket: Optional[str] = Query(default=None, description="Filter by primary_bucket"),
    tier: Optional[list[str]] = Query(default=None, description="Filter by published_tier"),
    search: Optional[str] = Query(default=None, description="Full-text search on name/tagline"),
    limit: int = Query(default=20, le=100),
    offset: int = Query(default=0, ge=0),
    _user: Optional[User] = Depends(get_optional_user),
    session: AsyncSession = Depends(get_session),
) -> list[PublicStartupSummary]:
    cache_key = redis_cache.key_feed(
        bucket=bucket.upper() if bucket else None,
        tier=tuple(t.upper() for t in tier) if tier else None,
        search=search.strip().lower() if search else None,
        limit=limit,
        offset=offset,
    )

    async def _load() -> list[dict]:
        stmt = select(Startup).where(Startup.state == StartupState.PUBLISHED)

        if bucket:
            stmt = stmt.where(Startup.primary_bucket == bucket.upper())
        if tier:
            upper_tiers = [t.upper() for t in tier]
            stmt = stmt.where(Startup.published_tier.in_(upper_tiers))

        stmt = stmt.order_by(Startup.published_at.desc()).offset(offset).limit(limit)
        result = await session.execute(stmt)
        startups = list(result.scalars().all())

        if search:
            term = search.strip().lower()
            startups = [
                s for s in startups
                if term in (s.name or "").lower() or term in (s.tagline or "").lower()
            ]

        return [PublicStartupSummary.model_validate(s).model_dump(mode="json") for s in startups]

    rows = await redis_cache.cache_aside(cache_key, _FEED_TTL_SECONDS, _load)
    return [PublicStartupSummary.model_validate(r) for r in rows]


@router.get("/startups/{slug}", response_model=PublicStartupDetail)
async def get_startup_profile(
    slug: str,
    session: AsyncSession = Depends(get_session),
) -> PublicStartupDetail:
    cache_key = redis_cache.key_startup_slug(slug)

    async def _load() -> dict | None:
        startup = (
            await session.execute(
                select(Startup).where(
                    Startup.slug == slug,
                    Startup.state == StartupState.PUBLISHED,
                )
            )
        ).scalar_one_or_none()
        if startup is None:
            return None

        badge = await _badge_for(session, startup.founder_id)
        return PublicStartupDetail(
            id=startup.id,
            slug=startup.slug,
            name=startup.name,
            tagline=startup.tagline,
            stage=startup.stage,
            primary_bucket=startup.primary_bucket,
            secondary_buckets=startup.secondary_buckets,
            published_tier=startup.published_tier,
            published_at=startup.published_at,
            description=startup.description,
            problem=startup.problem,
            solution=startup.solution,
            website=startup.website,
            founding_date=startup.founding_date,
            bucket_confidence=(
                float(startup.bucket_confidence) if startup.bucket_confidence is not None else None
            ),
            milestones=startup.milestones,
            revenue_range=startup.revenue_range,
            verified_founder=badge,
        ).model_dump(mode="json")

    payload = await redis_cache.cache_aside(cache_key, _PROFILE_TTL_SECONDS, _load)
    if payload is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Startup not found")
    return PublicStartupDetail.model_validate(payload)
