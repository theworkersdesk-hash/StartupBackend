"""Add password_reset_tokens table.

Stores only sha256(token) — the raw token never lands in the DB. Token is
single-use (used_at) and time-bounded (expires_at). One row per request;
old un-used rows are tolerated and naturally expire.

Revision ID: 0007
Revises: 0006
Create Date: 2026-05-20 00:00:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "0007"
down_revision: Union[str, None] = "0006"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    conn = op.get_bind()
    conn.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS password_reset_tokens (
                id UUID PRIMARY KEY,
                user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                token_hash VARCHAR(64) NOT NULL UNIQUE,
                expires_at TIMESTAMPTZ NOT NULL,
                used_at TIMESTAMPTZ NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_password_reset_tokens_user "
            "ON password_reset_tokens(user_id)"
        )
    )


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(text("DROP INDEX IF EXISTS ix_password_reset_tokens_user"))
    conn.execute(text("DROP TABLE IF EXISTS password_reset_tokens"))
