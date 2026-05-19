"""Connection-request lifecycle cron (UND-078).

V5 direct-email relay leaves connection rows in `EMAIL_SENT` indefinitely
until either the founder replies (webhook flips → `RESPONDED`) or 14 days
elapse with no reply — at which point we flip to `NO_RESPONSE`.

This module owns the 14-day flip. The reply webhook is a separate code path
(`app/routers/connections.py::reply_webhook`, deferred to UND-074).
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ConnectionRequest, ConnectionState

logger = logging.getLogger(__name__)

NO_RESPONSE_AFTER_DAYS = 14


async def run_connection_lifecycle(session: AsyncSession) -> None:
    """Flip EMAIL_SENT → NO_RESPONSE for connections older than 14 days."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=NO_RESPONSE_AFTER_DAYS)
    rows = (
        await session.execute(
            select(ConnectionRequest).where(
                ConnectionRequest.state == ConnectionState.EMAIL_SENT,
                ConnectionRequest.email_dispatched_at.is_not(None),
                ConnectionRequest.email_dispatched_at <= cutoff,
            )
        )
    ).scalars().all()
    flipped = 0
    for row in rows:
        row.state = ConnectionState.NO_RESPONSE
        flipped += 1
    if flipped:
        logger.info("connection_lifecycle: flipped %d to NO_RESPONSE", flipped)
