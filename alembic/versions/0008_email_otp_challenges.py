"""Add email_otp_challenges table.

Stores only sha256(otp) — the raw 6-digit code never lands in the DB. Each
challenge is single-use (used_at), time-bounded (expires_at), and capped on
attempts to defeat brute force.

Revision ID: 0008
Revises: 0007
Create Date: 2026-05-20 00:00:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "0008"
down_revision: Union[str, None] = "0007"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    conn = op.get_bind()
    conn.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS email_otp_challenges (
                id UUID PRIMARY KEY,
                user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                otp_hash VARCHAR(64) NOT NULL,
                expires_at TIMESTAMPTZ NOT NULL,
                used_at TIMESTAMPTZ NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_email_otp_challenges_user "
            "ON email_otp_challenges(user_id)"
        )
    )


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(text("DROP INDEX IF EXISTS ix_email_otp_challenges_user"))
    conn.execute(text("DROP TABLE IF EXISTS email_otp_challenges"))
