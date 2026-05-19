"""Web-search semantic cache (UND-020, Hardening Rule 5).

Adds pgvector extension + `web_search_cache` table for the 24h-TTL semantic
cache used by sub-agents. Embedding dimension is 1536 (OpenAI / Voyage
default); change with care — index needs a rebuild.

Revision ID: 0003
Revises: 0002
Create Date: 2026-05-11 00:00:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "0003"
down_revision: Union[str, None] = "0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


EMBEDDING_DIM = 1536


def upgrade() -> None:
    conn = op.get_bind()
    conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    conn.execute(
        text(
            f"""
            CREATE TABLE IF NOT EXISTS web_search_cache (
                id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                query_hash      VARCHAR(64) NOT NULL UNIQUE,
                query_text      TEXT NOT NULL,
                embedding       vector({EMBEDDING_DIM}) NOT NULL,
                results         JSONB NOT NULL,
                provider        VARCHAR(32) NOT NULL,
                tokens_in       INTEGER NOT NULL DEFAULT 0,
                hit_count       INTEGER NOT NULL DEFAULT 0,
                created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
                expires_at      TIMESTAMPTZ NOT NULL
            )
            """
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_web_search_cache_expires_at "
            "ON web_search_cache (expires_at)"
        )
    )
    # IVF flat ANN index for cosine similarity. Lists = 100 is fine to ~50k rows.
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_web_search_cache_embedding "
            "ON web_search_cache USING ivfflat (embedding vector_cosine_ops) "
            "WITH (lists = 100)"
        )
    )


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(text("DROP TABLE IF EXISTS web_search_cache"))
