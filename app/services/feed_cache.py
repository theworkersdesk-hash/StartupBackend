"""Public-feed read-through cache (UND-018, UND-088).

For Phase 1, the cache is a thin convenience: the feed query is cheap, but
the public profile and JSON-LD snippets are derived (badge join, rubric
consensus, tier label) so we keep a denormalized row in Mongo with a 5-minute
TTL. Bust on publish/hide/admin override.

The feed router stays the source of truth — if Mongo is unavailable or the
entry is missing, the cache layer transparently falls through to Postgres.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import FounderIdentity, Startup, StartupState
from app.services.mongo_repo import (
    get_feed_cache_entry,
    invalidate_feed_cache_entry,
    write_feed_cache_entry,
)

logger = logging.getLogger(__name__)

FEED_CACHE_TTL_SECONDS = 300  # 5 minutes


def _serialize_startup(startup: Startup, badge: dict | None) -> dict[str, Any]:
    return {
        "startup_id": str(startup.id),
        "slug": startup.slug,
        "name": startup.name,
        "tagline": startup.tagline,
        "description": startup.description,
        "problem": startup.problem,
        "solution": startup.solution,
        "stage": startup.stage.value if startup.stage else None,
        "primary_bucket": startup.primary_bucket,
        "secondary_buckets": startup.secondary_buckets or [],
        "published_tier": startup.published_tier.value if startup.published_tier else None,
        "published_at": startup.published_at.isoformat() if startup.published_at else None,
        "website": startup.website,
        "founding_date": startup.founding_date.isoformat() if startup.founding_date else None,
        "milestones": startup.milestones,
        "revenue_range": startup.revenue_range,
        "bucket_confidence": (
            float(startup.bucket_confidence) if startup.bucket_confidence is not None else None
        ),
        "verified_founder": badge,
    }


async def _badge_dict(session: AsyncSession, founder_id: uuid.UUID) -> dict | None:
    identity = (
        await session.execute(
            select(FounderIdentity).where(FounderIdentity.user_id == founder_id)
        )
    ).scalar_one_or_none()
    if identity is None:
        return None
    return {
        "id_type": identity.id_type.value if identity.id_type else None,
        "verified_at": identity.verified_at.isoformat() if identity.verified_at else None,
    }


async def get_or_build(session: AsyncSession, startup: Startup) -> dict[str, Any]:
    """Read-through cache: try Mongo first, fall back to building from Postgres."""
    try:
        cached = await get_feed_cache_entry(str(startup.id))
        if cached is not None:
            cached.pop("_id", None)
            return cached
    except Exception:  # noqa: BLE001 — Mongo is best-effort
        logger.exception("feed_cache: get failed; falling back to live build")

    badge = await _badge_dict(session, startup.founder_id)
    entry = _serialize_startup(startup, badge)
    try:
        await write_feed_cache_entry(dict(entry), ttl_seconds=FEED_CACHE_TTL_SECONDS)
    except Exception:  # noqa: BLE001
        logger.exception("feed_cache: write failed (non-fatal)")
    return entry


async def invalidate(startup_id: uuid.UUID | str) -> None:
    try:
        await invalidate_feed_cache_entry(str(startup_id))
    except Exception:  # noqa: BLE001
        logger.exception("feed_cache: invalidate failed (non-fatal)")


async def warm_published(session: AsyncSession, limit: int = 200) -> int:
    """Backfill cache for the most recent published startups. Called at startup."""
    stmt = (
        select(Startup)
        .where(Startup.state == StartupState.PUBLISHED)
        .order_by(Startup.published_at.desc().nullslast())
        .limit(limit)
    )
    rows = (await session.execute(stmt)).scalars().all()
    warmed = 0
    for row in rows:
        await get_or_build(session, row)
        warmed += 1
    logger.info("feed_cache: warmed %d published startups", warmed)
    return warmed


async def hit_rate_metric() -> dict[str, float | int]:
    """Placeholder hook for cache-hit-rate dashboards. Replace with real metric."""
    # The actual counter belongs in Redis (UND-053 telemetry); this is a stub
    # the admin dashboard can call until that lands.
    return {"hits": 0, "misses": 0, "hit_rate": 0.0, "ttl_seconds": FEED_CACHE_TTL_SECONDS}
