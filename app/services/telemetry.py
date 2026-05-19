"""Telemetry — small, append-only event log (UND-053).

Hooks anywhere a business-relevant event happens. Examples:

- founder.signup_completed
- founder.identity_verified
- startup.bucket_classified
- submission.queued / scored / published / discarded
- connection.interest_dispatched
- connection.responded
- admin.bucket_reclassified

This is *not* the audit log — `submission_ledger` + `cost_ledger` remain the
authoritative trails. Telemetry is the ergonomics layer feeding PostHog /
Grafana dashboards. Writes are best-effort: failures are swallowed so a flaky
event sink can never break a user-facing request.
"""
from __future__ import annotations

import logging
import uuid
from typing import Any, Mapping

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import TelemetryEvent

logger = logging.getLogger(__name__)


async def emit(
    session: AsyncSession,
    *,
    event_name: str,
    actor_type: str,
    actor_id: uuid.UUID | str | None = None,
    subject_type: str | None = None,
    subject_id: uuid.UUID | str | None = None,
    properties: Mapping[str, Any] | None = None,
) -> None:
    """Insert one row. Never raises — catches and logs."""
    try:
        row = TelemetryEvent(
            event_name=event_name,
            actor_type=actor_type,
            actor_id=_to_uuid(actor_id),
            subject_type=subject_type,
            subject_id=_to_uuid(subject_id),
            properties=dict(properties or {}),
        )
        session.add(row)
        # Caller controls commit. We flush so an FK error surfaces cheaply.
        await session.flush()
    except Exception:  # noqa: BLE001
        logger.exception("telemetry.emit failed event=%s", event_name)


def _to_uuid(v: uuid.UUID | str | None) -> uuid.UUID | None:
    if v is None:
        return None
    if isinstance(v, uuid.UUID):
        return v
    return uuid.UUID(str(v))
