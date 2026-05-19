"""Data Subject Rights endpoints (DPDP Act + IT Rules 2021).

- GET    /dsr/export   — full export of user's data (decrypted PII included)
- DELETE /dsr/delete   — schedules deletion (30-day SLA, append-only ledger)
- POST   /dsr/grievance — IT Rules 2021 grievance officer endpoint (UND-089)
- POST   /dsr/takedown  — third-party takedown / report (queues admin moderation)
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_session
from app.dependencies import get_current_user
from app.lib.crypto import decrypt_pii
from app.models import (
    AdminReviewQueue,
    ConnectionRequest,
    CostLedger,
    FounderIdentity,
    InvestorProfile,
    Startup,
    Submission,
    SubmissionLedger,
    User,
    UserState,
)
from app.schemas import GrievanceRequest, TakedownRequest

router = APIRouter(prefix="/dsr", tags=["dsr"])


@router.get("/export")
async def export_data(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Returns a structured snapshot of everything the platform holds for the
    caller. Decrypts PII server-side; never logged. Investor email is in
    Reply-To headers regardless, so it's plaintext in the export too.
    """
    full_name = await decrypt_pii(session, current_user.full_name_encrypted)
    email = await decrypt_pii(session, current_user.email_encrypted)
    whatsapp = await decrypt_pii(session, current_user.whatsapp_number_encrypted)

    identity = (
        await session.execute(select(FounderIdentity).where(FounderIdentity.user_id == current_user.id))
    ).scalar_one_or_none()
    identity_payload = None
    if identity is not None:
        identity_payload = {
            "id_type": identity.id_type.value,
            "id_value": await decrypt_pii(session, identity.id_value_encrypted),
            "authorized_signatory_pan": await decrypt_pii(
                session, identity.authorized_signatory_pan_encrypted
            ),
            "verified_at": identity.verified_at.isoformat() if identity.verified_at else None,
            "verification_method": identity.verification_method,
        }

    startups = (
        await session.execute(select(Startup).where(Startup.founder_id == current_user.id))
    ).scalars().all()
    submissions = (
        await session.execute(select(Submission).where(Submission.founder_id == current_user.id))
    ).scalars().all()
    ledger = (
        await session.execute(
            select(SubmissionLedger).where(
                SubmissionLedger.submission_id.in_([s.id for s in submissions])
            )
        )
    ).scalars().all() if submissions else []
    connections = (
        await session.execute(
            select(ConnectionRequest).where(
                (ConnectionRequest.investor_id == current_user.id)
                | (ConnectionRequest.founder_id == current_user.id)
            )
        )
    ).scalars().all()
    costs = (
        await session.execute(
            select(CostLedger).where(
                CostLedger.submission_id.in_([s.id for s in submissions])
            )
        )
    ).scalars().all() if submissions else []
    investor_profile = (
        await session.execute(select(InvestorProfile).where(InvestorProfile.user_id == current_user.id))
    ).scalar_one_or_none()

    return {
        "request_id": str(uuid.uuid4()),
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "user": {
            "id": str(current_user.id),
            "role": current_user.role.value,
            "state": current_user.state.value,
            "full_name": full_name,
            "email": email,
            "whatsapp": whatsapp,
            "created_at": current_user.created_at.isoformat(),
        },
        "founder_identity": identity_payload,
        "investor_profile": (
            {
                "display_name": investor_profile.display_name,
                "firm_name": investor_profile.firm_name,
                "linkedin_url": investor_profile.linkedin_url,
                "total_interests_sent": investor_profile.total_interests_sent,
            }
            if investor_profile is not None
            else None
        ),
        "startups": [
            {
                "id": str(s.id),
                "slug": s.slug,
                "name": s.name,
                "state": s.state.value,
                "primary_bucket": s.primary_bucket,
                "published_tier": s.published_tier.value if s.published_tier else None,
            }
            for s in startups
        ],
        "submissions": [
            {
                "id": str(s.id),
                "state": s.state,
                "submitted_at": s.submitted_at.isoformat() if s.submitted_at else None,
            }
            for s in submissions
        ],
        "submission_ledger": [
            {
                "submission_id": str(e.submission_id),
                "from_state": e.from_state,
                "to_state": e.to_state,
                "actor": e.actor,
                "created_at": e.created_at.isoformat(),
            }
            for e in ledger
        ],
        "connections": [
            {
                "id": str(c.id),
                "role": "investor" if c.investor_id == current_user.id else "founder",
                "state": c.state.value,
                "created_at": c.created_at.isoformat(),
            }
            for c in connections
        ],
        "cost_ledger": [
            {"stage": c.stage, "model": c.model, "cost_usd": float(c.cost_usd)} for c in costs
        ],
    }


@router.delete("/delete")
async def delete_data(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """DPDP: schedule erasure. Marks the user DELETED, retains append-only
    ledgers (Hardening Rule: ledgers are immutable). Cron-driven anonymization
    runs at the 30-day SLA mark.
    """
    requested_at = datetime.now(timezone.utc)
    current_user.state = UserState.DELETED
    current_user.deleted_at = requested_at
    await session.commit()
    return {
        "request_id": str(uuid.uuid4()),
        "user_id": str(current_user.id),
        "status": "scheduled",
        "requested_at": requested_at.isoformat(),
        "effective_by": (requested_at + timedelta(days=30)).isoformat(),
    }


@router.post("/grievance", status_code=status.HTTP_201_CREATED)
async def file_grievance(
    req: GrievanceRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """IT Rules 2021 grievance officer queue (UND-089). Acknowledged within
    24 hours, resolved within 15 days per regulation.
    """
    queue = AdminReviewQueue(
        target_type="grievance",
        target_id=current_user.id,
        state="PENDING",
        notes=f"[{req.category}] {req.summary}\n\n{req.details or ''}",
    )
    session.add(queue)
    await session.commit()
    return {
        "grievance_id": str(queue.id),
        "ack_within_hours": 24,
        "resolution_sla_days": 15,
    }


@router.post("/takedown", status_code=status.HTTP_201_CREATED)
async def file_takedown(
    req: TakedownRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Public takedown request — anyone (founder/investor/any user) can flag
    a startup profile or piece of content as unlawful/IP-infringing.
    """
    queue = AdminReviewQueue(
        target_type="takedown",
        target_id=req.target_id,
        state="PENDING",
        notes=f"[{req.target_type}] reporter={current_user.id} reason={req.reason}",
    )
    session.add(queue)
    await session.commit()
    return {"takedown_id": str(queue.id), "ack_within_hours": 36}
