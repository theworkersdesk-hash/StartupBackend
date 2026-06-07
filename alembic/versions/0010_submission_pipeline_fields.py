"""Submission pipeline-runner fields (Rule 3) + tier + payment gate flag.

Adds the bookkeeping columns the pipeline driver (app/services/pipeline.py)
needs to enforce the Rule-3 state machine:

- submissions.published_tier   — the consensus tier (Rule 2), mirrors startups.published_tier
- submissions.attempts         — retry counter (backoff 1/5/30 min, max 3 → DLQ)
- submissions.next_attempt_at  — gate for the exponential backoff
- submissions.processing_started_at — anchor for the 60-min hard timeout
- submissions.last_error       — most recent transient failure reason
- submissions.paid             — ₹199 Founders Club gate flag

Plus a partial index matching the pipeline's claim query
("WHERE state IN (active) AND paid AND next_attempt_at due").

Idempotent: ADD COLUMN IF NOT EXISTS / CREATE INDEX IF NOT EXISTS so a
partially-applied DB re-runs cleanly. The `tier` enum type already exists
(created in 0001 for startups.published_tier), so we reuse it.

Revision ID: 0010
Revises: 0009
Create Date: 2026-06-01 00:00:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "0010"
down_revision: Union[str, None] = "0009"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_ADD_COLUMNS: tuple[str, ...] = (
    "ALTER TABLE submissions ADD COLUMN IF NOT EXISTS published_tier tier",
    "ALTER TABLE submissions ADD COLUMN IF NOT EXISTS attempts INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE submissions ADD COLUMN IF NOT EXISTS next_attempt_at TIMESTAMPTZ",
    "ALTER TABLE submissions ADD COLUMN IF NOT EXISTS processing_started_at TIMESTAMPTZ",
    "ALTER TABLE submissions ADD COLUMN IF NOT EXISTS last_error TEXT",
    "ALTER TABLE submissions ADD COLUMN IF NOT EXISTS paid BOOLEAN NOT NULL DEFAULT false",
)

_CLAIM_INDEX = (
    "ix_submissions_pipeline_claim",
    "CREATE INDEX IF NOT EXISTS ix_submissions_pipeline_claim "
    "ON submissions(submitted_at) "
    "WHERE state IN ('QUEUED','VALIDATING','PROCESSING','SCORING') AND paid = true",
)

_DROP_COLUMNS: tuple[str, ...] = (
    "ALTER TABLE submissions DROP COLUMN IF EXISTS published_tier",
    "ALTER TABLE submissions DROP COLUMN IF EXISTS attempts",
    "ALTER TABLE submissions DROP COLUMN IF EXISTS next_attempt_at",
    "ALTER TABLE submissions DROP COLUMN IF EXISTS processing_started_at",
    "ALTER TABLE submissions DROP COLUMN IF EXISTS last_error",
    "ALTER TABLE submissions DROP COLUMN IF EXISTS paid",
)


def upgrade() -> None:
    conn = op.get_bind()
    for ddl in _ADD_COLUMNS:
        conn.execute(text(ddl))
    conn.execute(text(_CLAIM_INDEX[1]))


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(text(f"DROP INDEX IF EXISTS {_CLAIM_INDEX[0]}"))
    for ddl in _DROP_COLUMNS:
        conn.execute(text(ddl))
