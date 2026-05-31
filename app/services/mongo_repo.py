"""Thin typed wrappers over Motor for the three Phase-1 Mongo collections.

- `scoring_runs`     — one doc per (submission_id, run_index ∈ {1,2,3})
- `tier_decisions`   — derived consensus per submission_id
- `feed_cache`       — denormalized read model for the public feed

We don't define an ORM here; Mongo's value to this project is loose schema for
agent traces. Code that writes/reads goes through these helpers so the field
names stay consistent and indexes get ensured exactly once at startup.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from app.database import get_mongo_db

logger = logging.getLogger(__name__)


# ----- collection names (single source of truth) -----------------------------

SCORING_RUNS = "scoring_runs"
TIER_DECISIONS = "tier_decisions"
FEED_CACHE = "feed_cache"
REQUEST_LOGS = "request_logs"

# Support tickets are bucketed by user type — one collection per role, e.g.
# `support_tickets_founder`. See app/services/support.py.
SUPPORT_TICKET_COLLECTIONS = {
    "founder": "support_tickets_founder",
    "investor": "support_tickets_investor",
    "vibe_coder": "support_tickets_vibe_coder",
}


# ----- index setup -----------------------------------------------------------

async def ensure_indexes() -> None:
    """Create the minimum indexes the app expects. Idempotent."""
    from app.config import settings

    db = get_mongo_db()
    await db[SCORING_RUNS].create_index(
        [("submission_id", 1), ("run_index", 1)], unique=True
    )
    await db[SCORING_RUNS].create_index([("judge_model", 1), ("created_at", -1)])
    await db[TIER_DECISIONS].create_index("submission_id", unique=True)
    await db[FEED_CACHE].create_index("startup_id", unique=True)
    await db[FEED_CACHE].create_index([("published_at", -1)])
    await db[FEED_CACHE].create_index("expires_at", expireAfterSeconds=0)

    # request_logs: API request/response audit trail. The compound indexes are
    # ordered so the leading key (user_id / path / status_code / client_ip)
    # also serves equality-only filters on that key.
    await db[REQUEST_LOGS].create_index([("created_at", -1)])
    await db[REQUEST_LOGS].create_index([("user_id", 1), ("created_at", -1)])
    await db[REQUEST_LOGS].create_index([("path", 1), ("created_at", -1)])
    await db[REQUEST_LOGS].create_index([("status_code", 1), ("created_at", -1)])
    await db[REQUEST_LOGS].create_index([("client_ip", 1), ("created_at", -1)])
    # Time-bound retention so the log can't grow unbounded. Driven by
    # REQUEST_LOG_TTL_DAYS (0 disables expiry). create_index is idempotent but
    # cannot change expireAfterSeconds on an existing index, so drop+recreate
    # if the configured value drifted.
    ttl_days = settings.REQUEST_LOG_TTL_DAYS
    if ttl_days and ttl_days > 0:
        ttl_seconds = ttl_days * 86400
        try:
            await db[REQUEST_LOGS].create_index(
                "created_at", expireAfterSeconds=ttl_seconds, name="created_at_ttl"
            )
        except Exception:  # noqa: BLE001 — index option conflict on change
            await db[REQUEST_LOGS].drop_index("created_at_ttl")
            await db[REQUEST_LOGS].create_index(
                "created_at", expireAfterSeconds=ttl_seconds, name="created_at_ttl"
            )

    # support tickets: per-role collections, indexed for the active-count check
    # and the admin user-wise view.
    for coll in SUPPORT_TICKET_COLLECTIONS.values():
        await db[coll].create_index("ticket_id", unique=True)
        await db[coll].create_index([("user_id", 1), ("status", 1)])
        await db[coll].create_index([("user_id", 1), ("created_at", -1)])
        await db[coll].create_index([("status", 1), ("created_at", -1)])

    logger.info("mongo indexes ensured")


# ----- scoring_runs ----------------------------------------------------------

async def write_scoring_run(doc: dict[str, Any]) -> str:
    """Upsert a single judge run. Returns the inserted/updated _id as str."""
    db = get_mongo_db()
    doc.setdefault("created_at", datetime.now(timezone.utc))
    if "submission_id" not in doc or "run_index" not in doc:
        raise ValueError("scoring_run requires submission_id + run_index")
    result = await db[SCORING_RUNS].update_one(
        {"submission_id": doc["submission_id"], "run_index": doc["run_index"]},
        {"$set": doc},
        upsert=True,
    )
    return str(result.upserted_id) if result.upserted_id else f"{doc['submission_id']}#{doc['run_index']}"


async def get_scoring_runs(submission_id: str) -> list[dict]:
    db = get_mongo_db()
    cursor = db[SCORING_RUNS].find({"submission_id": submission_id}).sort("run_index", 1)
    return [d async for d in cursor]


# ----- tier_decisions --------------------------------------------------------

async def write_tier_decision(
    *,
    submission_id: str,
    modal_tier: str,
    agreement: int,
    runs_considered: list[int],
    needs_human_review: bool,
    rubric_consensus: dict | None = None,
) -> None:
    db = get_mongo_db()
    await db[TIER_DECISIONS].update_one(
        {"submission_id": submission_id},
        {
            "$set": {
                "submission_id": submission_id,
                "modal_tier": modal_tier,
                "agreement": agreement,
                "runs_considered": runs_considered,
                "needs_human_review": needs_human_review,
                "rubric_consensus": rubric_consensus or {},
                "decided_at": datetime.now(timezone.utc),
            }
        },
        upsert=True,
    )


async def get_tier_decision(submission_id: str) -> dict | None:
    db = get_mongo_db()
    return await db[TIER_DECISIONS].find_one({"submission_id": submission_id})


# ----- feed_cache ------------------------------------------------------------

async def get_feed_cache_entry(startup_id: str) -> dict | None:
    db = get_mongo_db()
    return await db[FEED_CACHE].find_one({"startup_id": startup_id})


async def write_feed_cache_entry(entry: dict[str, Any], ttl_seconds: int = 300) -> None:
    """Write a denormalized startup-feed row.

    `expires_at` is an absolute Mongo-TTL boundary — the TTL index on
    `expires_at` (expireAfterSeconds=0) deletes the doc when it lapses.
    """
    db = get_mongo_db()
    now = datetime.now(timezone.utc)
    entry["startup_id"] = entry["startup_id"]
    entry["cached_at"] = now
    entry["expires_at"] = datetime.fromtimestamp(now.timestamp() + ttl_seconds, tz=timezone.utc)
    await db[FEED_CACHE].update_one(
        {"startup_id": entry["startup_id"]},
        {"$set": entry},
        upsert=True,
    )


async def invalidate_feed_cache_entry(startup_id: str) -> None:
    db = get_mongo_db()
    await db[FEED_CACHE].delete_one({"startup_id": startup_id})
