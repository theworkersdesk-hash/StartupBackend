"""Email re-verification cron (UND-051, Hardening Rule 8).

Every founder/investor must re-verify their email every 90 days. If the
`next_reverification_due` timestamp has passed and 14 grace days have elapsed
without a re-verify, flip `is_stale = true`. Stale email users:

- Founders: still see their dashboard, but new investor notifications are
  blocked at the relay step.
- Investors: cannot send new Interested taps until they re-verify.

The actual deliverability + MX call is a third-party API (ZeroBounce et al.,
UND-052) and is on hold. This cron only flips state based on dates — the
re-verification UI POST handler resets `is_stale` and bumps the due date.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import UserEmailState

logger = logging.getLogger(__name__)

REVERIFY_INTERVAL_DAYS = 90
GRACE_PERIOD_DAYS = 14


async def run_email_reverify_sweep(session: AsyncSession) -> None:
    """Flip `is_stale=true` for emails past their re-verify due date + grace."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=GRACE_PERIOD_DAYS)
    rows = (
        await session.execute(
            select(UserEmailState).where(
                UserEmailState.next_reverification_due.is_not(None),
                UserEmailState.next_reverification_due <= cutoff,
                UserEmailState.is_stale.is_(False),
            )
        )
    ).scalars().all()
    flipped = 0
    for row in rows:
        row.is_stale = True
        flipped += 1
    if flipped:
        logger.info("email_reverify: flagged %d emails as stale", flipped)


def next_due_after(verified_at: datetime) -> datetime:
    """Compute the next re-verification deadline from a fresh verify timestamp."""
    return verified_at + timedelta(days=REVERIFY_INTERVAL_DAYS)
