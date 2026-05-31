"""Add unique username column to users.

New signups (founder, investor, vibe coder) collect a username at the form
layer; the previous schema silently dropped it. This migration adds a
``users.username`` column with a unique constraint enforced at the database
level. The column is NULL-able so existing rows aren't violated — Postgres
treats multiple NULLs as distinct under UNIQUE — while every fresh signup
must supply one (enforced by the Pydantic schema, not the DB).

Revision ID: 0006
Revises: 0005
Create Date: 2026-05-20 00:00:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "0006"
down_revision: Union[str, None] = "0005"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    conn = op.get_bind()
    conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS username VARCHAR(40) NULL"))
    conn.execute(
        text(
            "CREATE UNIQUE INDEX IF NOT EXISTS ix_users_username_unique "
            "ON users (LOWER(username)) WHERE username IS NOT NULL"
        )
    )


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(text("DROP INDEX IF EXISTS ix_users_username_unique"))
    conn.execute(text("ALTER TABLE users DROP COLUMN IF EXISTS username"))
