"""Retention service (Hardening Rule 4 + PLAN_V5 §5).

- Video R2 keys: 90 days, then auto-delete (lifecycle policy stub here).
- Transcripts, rubric JSON, citations: indefinite retention.
- `legal_hold_flag` on retention_policy extends retention indefinitely.

The actual R2 lifecycle policy is applied via `infra/cloudflare/` (UND-019, on
hold). This module owns the *application-side* policy: writing the expected
expiry on submission creation, and running the sweep cron (UND-082).
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import RetentionPolicy, Submission

logger = logging.getLogger(__name__)

VIDEO_RETENTION_DAYS = 90


async def stamp_retention_on_submit(session: AsyncSession, submission_id: uuid.UUID) -> None:
    existing = (
        await session.execute(
            select(RetentionPolicy).where(RetentionPolicy.submission_id == submission_id)
        )
    ).scalar_one_or_none()
    if existing is not None:
        return
    expires = datetime.now(timezone.utc) + timedelta(days=VIDEO_RETENTION_DAYS)
    session.add(
        RetentionPolicy(
            submission_id=submission_id,
            video_expires_at=expires,
            legal_hold_flag=False,
        )
    )


async def run_retention_sweep(session: AsyncSession) -> None:
    """Scheduler entry-point (UND-082). Delegates to `sweep_expired_videos`."""
    affected = await sweep_expired_videos(session)
    if affected:
        logger.info("retention sweep nulled %d submissions", len(affected))


async def sweep_expired_videos(session: AsyncSession) -> list[uuid.UUID]:
    """Sweep submissions whose video retention has lapsed.

    Returns the list of submission_ids whose video_r2_key was nulled. Caller
    (scheduler) is responsible for issuing the R2 delete via the eventual
    cloudflare client (UND-019).
    """
    now = datetime.now(timezone.utc)
    rows = (
        await session.execute(
            select(RetentionPolicy)
            .where(
                RetentionPolicy.video_expires_at <= now,
                RetentionPolicy.legal_hold_flag.is_(False),
                RetentionPolicy.deletion_triggered_at.is_(None),
            )
        )
    ).scalars().all()

    affected: list[uuid.UUID] = []
    for r in rows:
        sub = (
            await session.execute(select(Submission).where(Submission.id == r.submission_id))
        ).scalar_one_or_none()
        if sub is None or sub.video_r2_key is None:
            r.deletion_triggered_at = now
            continue
        logger.info("retention sweep: nulling video_r2_key for %s", sub.id)
        sub.video_r2_key = None
        r.deletion_triggered_at = now
        affected.append(sub.id)
    return affected
