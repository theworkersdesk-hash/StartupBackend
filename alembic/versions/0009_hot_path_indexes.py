"""Hot-path indexes for query patterns missed by 0001.

Each index here matches a real WHERE clause in the current routers/services:

- submissions(founder_id) — every founder dashboard query
- submissions(state) — admin queue ("WHERE state = 'VALIDATING'")
- submissions(identity_id) — rate-limit lookup joins on this
- users(role, state) — admin founder/investor queue
- admin_review_queue(state, created_at) — pending queue ordered FIFO
- retention_policy partial — scheduler scans for expired videos
- user_email_state partial — 90-day re-verify cron

CREATE INDEX IF NOT EXISTS is used so re-running on a partially-applied DB
is safe. No CONCURRENTLY: alembic wraps in a transaction by default and the
tables here are too small to need it.

Revision ID: 0009
Revises: 0008
Create Date: 2026-05-22 00:00:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "0009"
down_revision: Union[str, None] = "0008"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_INDEXES: tuple[tuple[str, str], ...] = (
    ("ix_submissions_founder_id", "CREATE INDEX IF NOT EXISTS ix_submissions_founder_id ON submissions(founder_id)"),
    ("ix_submissions_state", "CREATE INDEX IF NOT EXISTS ix_submissions_state ON submissions(state)"),
    ("ix_submissions_identity_id", "CREATE INDEX IF NOT EXISTS ix_submissions_identity_id ON submissions(identity_id)"),
    ("ix_users_role_state", "CREATE INDEX IF NOT EXISTS ix_users_role_state ON users(role, state)"),
    (
        "ix_admin_review_queue_state_created",
        "CREATE INDEX IF NOT EXISTS ix_admin_review_queue_state_created "
        "ON admin_review_queue(state, created_at)",
    ),
    (
        "ix_retention_policy_video_expires_pending",
        "CREATE INDEX IF NOT EXISTS ix_retention_policy_video_expires_pending "
        "ON retention_policy(video_expires_at) "
        "WHERE deletion_triggered_at IS NULL AND legal_hold_flag = false",
    ),
    (
        "ix_user_email_state_reverify_due",
        "CREATE INDEX IF NOT EXISTS ix_user_email_state_reverify_due "
        "ON user_email_state(next_reverification_due) "
        "WHERE is_stale = false AND next_reverification_due IS NOT NULL",
    ),
)


def upgrade() -> None:
    conn = op.get_bind()
    for _, ddl in _INDEXES:
        conn.execute(text(ddl))


def downgrade() -> None:
    conn = op.get_bind()
    for name, _ in _INDEXES:
        conn.execute(text(f"DROP INDEX IF EXISTS {name}"))
