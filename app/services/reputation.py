"""Investor reputation rollups (UND-100).

Recomputes per-investor `response_rate_lifetime` and `response_rate_30d`
metrics on `investor_profile`. Rates are bounded [0, 1] and stored as
`Numeric(5, 4)`; `None` means "no signal yet" (no dispatched interests in
the window).

The denominator is interests *dispatched* (`EMAIL_SENT | RESPONDED |
NO_RESPONSE | FLAGGED_SPAM`) — i.e. anything that actually reached the
founder. `EMAIL_FAILED` is excluded so a bad email pipeline doesn't tank
investor reputation. The numerator is `RESPONDED`.

Runs hourly; one query per investor with a connection-request in the last
30 days. Small enough to brute-force at Phase-1 scale; a single window
aggregate query is the upgrade path when this gets slow.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ConnectionRequest, ConnectionState, InvestorProfile

logger = logging.getLogger(__name__)

# Anything except a delivery failure counts as a "dispatched" interest.
_DENOMINATOR_STATES = (
    ConnectionState.EMAIL_SENT,
    ConnectionState.RESPONDED,
    ConnectionState.NO_RESPONSE,
    ConnectionState.FLAGGED_SPAM,
)


def _rate(numerator: int, denominator: int) -> Decimal | None:
    if denominator <= 0:
        return None
    return (Decimal(numerator) / Decimal(denominator)).quantize(Decimal("0.0001"))


async def _rates_for_investor(
    session: AsyncSession, investor_id, since: datetime | None
) -> tuple[Decimal | None, int, int]:
    stmt = select(
        func.count().label("denom"),
        func.sum(
            case((ConnectionRequest.state == ConnectionState.RESPONDED, 1), else_=0)
        ).label("num"),
    ).where(
        ConnectionRequest.investor_id == investor_id,
        ConnectionRequest.state.in_(_DENOMINATOR_STATES),
    )
    if since is not None:
        stmt = stmt.where(ConnectionRequest.created_at >= since)
    row = (await session.execute(stmt)).one()
    denom = int(row.denom or 0)
    num = int(row.num or 0)
    return _rate(num, denom), num, denom


async def run_reputation_rollup(session: AsyncSession) -> None:
    """Recompute lifetime + 30d response rate for every investor with a recent connection."""
    thirty_days_ago = datetime.now(timezone.utc) - timedelta(days=30)
    investor_ids = (
        await session.execute(
            select(ConnectionRequest.investor_id)
            .where(ConnectionRequest.created_at >= thirty_days_ago)
            .group_by(ConnectionRequest.investor_id)
        )
    ).scalars().all()

    if not investor_ids:
        return

    profiles = (
        await session.execute(
            select(InvestorProfile).where(InvestorProfile.user_id.in_(investor_ids))
        )
    ).scalars().all()
    by_user = {p.user_id: p for p in profiles}

    updated = 0
    for inv_id in investor_ids:
        profile = by_user.get(inv_id)
        if profile is None:
            continue
        lifetime_rate, _, _ = await _rates_for_investor(session, inv_id, since=None)
        recent_rate, recent_num, recent_denom = await _rates_for_investor(
            session, inv_id, since=thirty_days_ago
        )
        profile.response_rate_lifetime = lifetime_rate
        profile.response_rate_30d = recent_rate
        profile.total_responses_received = recent_num if recent_denom else profile.total_responses_received
        updated += 1
    if updated:
        logger.info("reputation_rollup: refreshed %d investor profiles", updated)
