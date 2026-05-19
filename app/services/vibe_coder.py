"""Vibe-coder business rules.

These are the invariants enforced here (vs. via DB constraints / triggers):

- A vibe coder can hold at most 3 projects total (DB also enforces this via
  `sequence_no BETWEEN 1 AND 3` + UNIQUE(vibe_coder_id, sequence_no); we
  pre-check here for a cleaner 409 response).
- Project `name` is immutable post-insert (DB trigger
  `trg_vibe_projects_block_name_update` is the hard guardrail; the API layer
  rejects name changes earlier so the user gets a clear 422).
- Project rows are never deleted (DB trigger
  `trg_vibe_projects_block_delete`). Use `state=HIDDEN`.
- A peer rater can rate at most 3 distinct projects (lifetime). One rating
  per (rater, project). The per-pair uniqueness is a DB constraint; the
  3-distinct-projects cap is enforced here.
"""
from __future__ import annotations

import re
import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import VibeProject, VibeProjectPeerRating

MAX_PROJECTS_PER_VIBE_CODER = 3
MAX_DISTINCT_PROJECTS_RATED_PER_PEER = 3


async def count_projects(session: AsyncSession, vibe_coder_id: uuid.UUID) -> int:
    return int(
        (
            await session.execute(
                select(func.count())
                .select_from(VibeProject)
                .where(VibeProject.vibe_coder_id == vibe_coder_id)
            )
        ).scalar_one()
    )


async def next_sequence_no(session: AsyncSession, vibe_coder_id: uuid.UUID) -> int:
    """Returns the next free slot in 1..3 for this coder. Raises if full."""
    used: set[int] = set(
        (
            await session.execute(
                select(VibeProject.sequence_no).where(
                    VibeProject.vibe_coder_id == vibe_coder_id
                )
            )
        ).scalars().all()
    )
    for n in (1, 2, 3):
        if n not in used:
            return n
    raise ValueError("vibe coder already has 3 projects (max)")


async def distinct_projects_rated_by(session: AsyncSession, rater_id: uuid.UUID) -> int:
    return int(
        (
            await session.execute(
                select(func.count(func.distinct(VibeProjectPeerRating.project_id))).where(
                    VibeProjectPeerRating.rater_id == rater_id
                )
            )
        ).scalar_one()
    )


_SLUG_RE = re.compile(r"[^a-z0-9]+")


def slugify(name: str) -> str:
    s = _SLUG_RE.sub("-", name.strip().lower()).strip("-")
    return s[:120] or "project"


async def make_unique_slug(session: AsyncSession, name: str) -> str:
    """Returns a slug guaranteed-unique against `vibe_projects.slug` at call time.

    Caller still has to handle a possible race-condition unique-violation on insert.
    """
    base = slugify(name)
    candidate = base
    suffix = 2
    while True:
        existing = (
            await session.execute(select(VibeProject.id).where(VibeProject.slug == candidate))
        ).scalar_one_or_none()
        if existing is None:
            return candidate
        candidate = f"{base}-{suffix}"
        suffix += 1
