"""Redis read-through cache.

Used by hot read paths only — listed in `redis/AGENTS.md` allow-list:
- `cache:bucket-opts`            — 24 h, the 23+OTHER dropdown
- `cache:feed:*`                 — 60 s, public feed listings
- `cache:startup:slug:*`         — 60 s, public startup profile
- `cache:investor:public:*`      — 5 min, public investor profile
- `otp:*`                        — 10 min, KYC OTP challenges
- `rate:*`                       — varies, sliding-window counters

DO NOT cache:
- Auth or signup flows.
- Write paths (anything that mutates state).
- Append-only ledgers (`submission_ledger`, `cost_ledger`).
- Founder dashboards or admin queues — those read PII; the cache must
  not become a side-channel that survives PII rotation.

Behavior on Redis errors: log + return None for reads, log + drop for
writes. The caller falls through to the source of truth (Postgres /
Mongo). Caching is an optimization, never a correctness dependency.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Awaitable, Callable, Optional

import redis.asyncio as redis_async

from app.config import settings

logger = logging.getLogger(__name__)

# Module-level singleton, lazily created. redis.asyncio.Redis is safe to
# share across coroutines — it uses a connection pool internally.
_client: Optional[redis_async.Redis] = None


def _get_client() -> redis_async.Redis:
    global _client
    if _client is None:
        _client = redis_async.from_url(
            settings.redis_url,
            encoding="utf-8",
            decode_responses=True,
        )
    return _client


async def close() -> None:
    """Called from FastAPI lifespan shutdown."""
    global _client
    if _client is not None:
        try:
            await _client.aclose()
        except Exception:  # noqa: BLE001
            logger.exception("redis_cache: close failed")
        _client = None


async def ping() -> bool:
    """Returns True if Redis is reachable. Used by /health."""
    try:
        return bool(await _get_client().ping())
    except Exception:  # noqa: BLE001
        logger.exception("redis_cache: ping failed")
        return False


# ---- JSON cache primitives ---------------------------------------------

async def cache_get(key: str) -> Any | None:
    """Returns the JSON-decoded value at `key`, or None on miss / error."""
    try:
        raw = await _get_client().get(key)
        if raw is None:
            return None
        return json.loads(raw)
    except Exception:  # noqa: BLE001
        logger.exception("redis_cache: GET %s failed", key)
        return None


async def cache_set(key: str, value: Any, ttl_seconds: int) -> None:
    try:
        payload = json.dumps(value, default=str)
        await _get_client().set(key, payload, ex=ttl_seconds)
    except Exception:  # noqa: BLE001
        logger.exception("redis_cache: SET %s failed", key)


async def cache_delete(*keys: str) -> None:
    if not keys:
        return
    try:
        await _get_client().delete(*keys)
    except Exception:  # noqa: BLE001
        logger.exception("redis_cache: DEL %s failed", keys)


async def cache_delete_pattern(pattern: str) -> int:
    """SCAN + DELETE for prefix-style invalidation. Returns count removed."""
    removed = 0
    try:
        client = _get_client()
        async for key in client.scan_iter(match=pattern, count=200):
            await client.delete(key)
            removed += 1
    except Exception:  # noqa: BLE001
        logger.exception("redis_cache: SCAN %s failed", pattern)
    return removed


async def cache_aside(
    key: str,
    ttl_seconds: int,
    loader: Callable[[], Awaitable[Any]],
) -> Any:
    """Read-through: try Redis, fall back to loader(), then warm Redis.

    The loader is awaited only on miss. If Redis is down, loader() runs
    on every call but the response is still correct.
    """
    cached = await cache_get(key)
    if cached is not None:
        return cached
    value = await loader()
    if value is not None:
        await cache_set(key, value, ttl_seconds=ttl_seconds)
    return value


# ---- Plain string primitives (for OTP challenges) ----------------------

async def kv_set_string(key: str, value: str, ttl_seconds: int) -> None:
    try:
        await _get_client().set(key, value, ex=ttl_seconds)
    except Exception:  # noqa: BLE001
        logger.exception("redis_cache: SET str %s failed", key)


async def kv_get_string(key: str) -> str | None:
    try:
        return await _get_client().get(key)
    except Exception:  # noqa: BLE001
        logger.exception("redis_cache: GET str %s failed", key)
        return None


async def kv_delete(key: str) -> None:
    await cache_delete(key)


# ---- Rate limiting (brute-force / abuse) --------------------------------

async def rate_limit_hit(key: str, *, limit: int, window_seconds: int) -> bool:
    """Fixed-window counter. Returns True if this hit is WITHIN the limit,
    False once the limit is exceeded for the window.

    Fails OPEN: if Redis is unreachable we return True (allow) rather than
    locking everyone out — availability over a best-effort throttle. The
    counter is INCR'd atomically and the TTL is set on first hit.
    """
    redis_key = f"rate:{key}"
    try:
        client = _get_client()
        current = await client.incr(redis_key)
        if current == 1:
            await client.expire(redis_key, window_seconds)
        return current <= limit
    except Exception:  # noqa: BLE001
        logger.exception("redis_cache: rate_limit INCR %s failed", redis_key)
        return True


# ---- Convention helpers -------------------------------------------------
# Keep key construction in one place so invalidation can't drift from
# writes.

def key_bucket_options() -> str:
    return "cache:bucket-opts:v1"


def key_feed(bucket: str | None, tier: tuple[str, ...] | None, search: str | None,
             limit: int, offset: int) -> str:
    tier_part = "-".join(sorted(tier)) if tier else "any"
    return f"cache:feed:v1:{bucket or 'any'}:{tier_part}:{search or 'any'}:{limit}:{offset}"


def key_startup_slug(slug: str) -> str:
    return f"cache:startup:slug:v1:{slug}"


def key_investor_public(user_id: str) -> str:
    return f"cache:investor:public:v1:{user_id}"


def key_otp_challenge(challenge_id: str) -> str:
    return f"otp:challenge:{challenge_id}"


async def invalidate_feed_listings() -> int:
    """Bust every feed listing variant. Called on publish/hide/admin reclassify."""
    return await cache_delete_pattern("cache:feed:v1:*")


async def invalidate_startup(slug: str) -> None:
    await cache_delete(key_startup_slug(slug))


async def invalidate_investor_public(user_id: str) -> None:
    await cache_delete(key_investor_public(user_id))
