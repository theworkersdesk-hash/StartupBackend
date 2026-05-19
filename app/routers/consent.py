"""Consent capture (UND-054, DPDP).

DPDP Act requires explicit, purpose-bound consent for data processing.
Distinct purposes the platform asks about:

- `terms_of_service` — required at signup
- `submission_processing` — required at every submission (AI judges run on data)
- `video_retention_90d` — explicit nod that pitch videos persist 90 days
- `marketing_email` — optional
- `whatsapp_notifications` — optional but strongly encouraged

Each flip lands in `consent_records` (append-only). Reading "current consent"
means selecting the latest row per `(user_id, purpose)`.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, StringConstraints
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_session
from app.dependencies import get_current_user
from app.models import ConsentRecord, User
from app.services.telemetry import emit

router = APIRouter(prefix="/consent", tags=["consent"])

VALID_PURPOSES = {
    "terms_of_service",
    "submission_processing",
    "video_retention_90d",
    "marketing_email",
    "whatsapp_notifications",
}


class ConsentSetRequest(BaseModel):
    purpose: Annotated[str, StringConstraints(min_length=2, max_length=64)]
    granted: bool
    version: Annotated[str, StringConstraints(min_length=1, max_length=32)] = "1.0"


class ConsentRecordResp(BaseModel):
    purpose: str
    granted: bool
    version: str
    granted_at: datetime


@router.post("", status_code=status.HTTP_201_CREATED)
async def set_consent(
    req: ConsentSetRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    if req.purpose not in VALID_PURPOSES:
        return {"error": "unknown_purpose", "valid": sorted(VALID_PURPOSES)}
    record = ConsentRecord(
        user_id=current_user.id,
        purpose=req.purpose,
        granted=req.granted,
        version=req.version,
        ip_addr=(request.client.host if request.client else None),
        user_agent=request.headers.get("user-agent"),
    )
    session.add(record)
    await emit(
        session,
        event_name="consent.recorded",
        actor_type="user",
        actor_id=current_user.id,
        subject_type="consent",
        subject_id=None,
        properties={"purpose": req.purpose, "granted": req.granted, "version": req.version},
    )
    await session.commit()
    return {"id": str(record.id), "purpose": req.purpose, "granted": req.granted}


@router.get("/mine")
async def get_my_consent(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Latest consent state per purpose for the caller."""
    rows = (
        await session.execute(
            select(ConsentRecord)
            .where(ConsentRecord.user_id == current_user.id)
            .order_by(ConsentRecord.created_at.desc())
        )
    ).scalars().all()
    seen: dict[str, ConsentRecord] = {}
    for r in rows:
        seen.setdefault(r.purpose, r)
    return {
        "user_id": str(current_user.id),
        "as_of": datetime.now(timezone.utc).isoformat(),
        "consents": [
            {
                "purpose": purpose,
                "granted": rec.granted,
                "version": rec.version,
                "granted_at": rec.created_at.isoformat(),
            }
            for purpose, rec in sorted(seen.items())
        ],
    }
