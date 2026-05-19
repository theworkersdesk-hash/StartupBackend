"""pgvector semantic cache for web-search results (UND-020, Hardening Rule 5).

Workers running sub-agents must `lookup(query, embedding)` before paying the
search-API fee. Hit window: 24h. Target hit rate: ≥ 40%. Misses get a fresh
search; the worker calls `record(query, embedding, results, provider)` to
persist the result.

Postgres holds the truth (so we don't lose the cache on Redis flushes); the
ANN index on `vector_cosine_ops` keeps the cosine-similarity lookup cheap.
"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Sequence

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

TTL_HOURS = 24
SIMILARITY_THRESHOLD = 0.92  # cosine sim: ≥ 0.92 = effectively the same query


def _hash_query(query: str) -> str:
    return hashlib.sha256(query.strip().lower().encode("utf-8")).hexdigest()


def _embedding_literal(embedding: Sequence[float]) -> str:
    """Format a list of floats as a pgvector literal: '[0.1,0.2,...]'."""
    return "[" + ",".join(f"{float(x):.7f}" for x in embedding) + "]"


async def lookup(
    session: AsyncSession,
    *,
    query: str,
    embedding: Sequence[float],
) -> dict[str, Any] | None:
    """Return cached results if a sufficiently-similar live row exists."""
    now = datetime.now(timezone.utc)
    exact = (
        await session.execute(
            text(
                """
                SELECT results, hit_count
                FROM web_search_cache
                WHERE query_hash = :h AND expires_at > :now
                LIMIT 1
                """
            ),
            {"h": _hash_query(query), "now": now},
        )
    ).first()
    if exact is not None:
        await session.execute(
            text(
                "UPDATE web_search_cache SET hit_count = hit_count + 1 "
                "WHERE query_hash = :h"
            ),
            {"h": _hash_query(query)},
        )
        return exact._mapping["results"]

    # Semantic fallback: nearest neighbor under the cosine-distance threshold.
    emb_literal = _embedding_literal(embedding)
    row = (
        await session.execute(
            text(
                f"""
                SELECT id, results, 1 - (embedding <=> '{emb_literal}'::vector) AS similarity
                FROM web_search_cache
                WHERE expires_at > :now
                ORDER BY embedding <=> '{emb_literal}'::vector
                LIMIT 1
                """
            ),
            {"now": now},
        )
    ).first()
    if row is None:
        return None
    if row._mapping["similarity"] < SIMILARITY_THRESHOLD:
        return None
    await session.execute(
        text("UPDATE web_search_cache SET hit_count = hit_count + 1 WHERE id = :id"),
        {"id": row._mapping["id"]},
    )
    return row._mapping["results"]


async def record(
    session: AsyncSession,
    *,
    query: str,
    embedding: Sequence[float],
    results: list[dict] | dict,
    provider: str,
    tokens_in: int = 0,
) -> None:
    """Persist a fresh search result with a 24h expiry."""
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(hours=TTL_HOURS)
    emb_literal = _embedding_literal(embedding)
    await session.execute(
        text(
            f"""
            INSERT INTO web_search_cache
                (query_hash, query_text, embedding, results, provider, tokens_in, expires_at)
            VALUES
                (:h, :q, '{emb_literal}'::vector, :r::jsonb, :p, :t, :exp)
            ON CONFLICT (query_hash) DO UPDATE SET
                results = EXCLUDED.results,
                provider = EXCLUDED.provider,
                tokens_in = EXCLUDED.tokens_in,
                expires_at = EXCLUDED.expires_at
            """
        ),
        {
            "h": _hash_query(query),
            "q": query,
            "r": json.dumps(results),
            "p": provider,
            "t": tokens_in,
            "exp": expires_at,
        },
    )


async def stats(session: AsyncSession) -> dict[str, Any]:
    """Returns coarse cache-health metrics for the admin dashboard."""
    now = datetime.now(timezone.utc)
    row = (
        await session.execute(
            text(
                """
                SELECT
                    COUNT(*)::int                         AS rows_live,
                    COALESCE(SUM(hit_count), 0)::int      AS lifetime_hits,
                    COALESCE(AVG(hit_count), 0)::float    AS avg_hits_per_row
                FROM web_search_cache
                WHERE expires_at > :now
                """
            ),
            {"now": now},
        )
    ).one()
    return {
        "rows_live": int(row._mapping["rows_live"]),
        "lifetime_hits": int(row._mapping["lifetime_hits"]),
        "avg_hits_per_row": float(row._mapping["avg_hits_per_row"]),
        "ttl_hours": TTL_HOURS,
        "similarity_threshold": SIMILARITY_THRESHOLD,
    }
