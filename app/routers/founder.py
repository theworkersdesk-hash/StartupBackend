"""Founder-private endpoints — dashboard, inbox, appeals, scoring view.

V5: the inbox shows received interest emails (relay model), not double-opt-in
accept/pass cards. Reply happens in the founder's own email client; status is
tracked server-side via the reply-tracking webhook (UND-099, on hold).
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_session
from app.dependencies import get_current_founder
from app.lib.crypto import decrypt_pii
from app.models import (
    ConnectionRequest,
    ConnectionState,
    FounderIdentity,
    InvestorProfile,
    Startup,
    Submission,
    SubmissionLedger,
    User,
)
from app.schemas import (
    FounderInboxItem,
    FounderProfileResp,
    FounderSubmissionStatus,
    InvestorSnippet,
)

router = APIRouter(prefix="/founder", tags=["founder"])


@router.get("/me", response_model=FounderProfileResp)
async def get_me(
    founder: User = Depends(get_current_founder),
    session: AsyncSession = Depends(get_session),
) -> FounderProfileResp:
    """Founder dashboard greeting — the *only* place a founder's real name is
    returned by the API."""
    identity = (
        await session.execute(
            select(FounderIdentity).where(FounderIdentity.user_id == founder.id)
        )
    ).scalar_one_or_none()
    full_name = await decrypt_pii(session, founder.full_name_encrypted)
    email = await decrypt_pii(session, founder.email_encrypted)
    return FounderProfileResp(
        user_id=founder.id,
        full_name=full_name,
        email=email,
        state=founder.state,
        identity_verified_at=identity.verified_at if identity else None,
        identity_type=identity.id_type if identity else None,
    )


@router.get("/inbox", response_model=list[FounderInboxItem])
async def get_inbox(
    founder: User = Depends(get_current_founder),
    session: AsyncSession = Depends(get_session),
    limit: int = 50,
    offset: int = 0,
) -> list[FounderInboxItem]:
    rows = (
        await session.execute(
            select(ConnectionRequest, InvestorProfile, Startup)
            .join(InvestorProfile, InvestorProfile.user_id == ConnectionRequest.investor_id)
            .join(Startup, Startup.id == ConnectionRequest.startup_id)
            .where(ConnectionRequest.founder_id == founder.id)
            .order_by(desc(ConnectionRequest.created_at))
            .offset(offset)
            .limit(limit)
        )
    ).all()

    items: list[FounderInboxItem] = []
    for conn, inv, startup in rows:
        items.append(
            FounderInboxItem(
                connection_id=conn.id,
                startup_id=conn.startup_id,
                startup_name=startup.name,
                state=conn.state,
                message=conn.message,
                created_at=conn.created_at,
                responded_at=conn.responded_at,
                email_dispatched_at=conn.email_dispatched_at,
                email_delivered_at=conn.email_delivered_at,
                investor=InvestorSnippet(
                    user_id=inv.user_id,
                    display_name=inv.display_name,
                    firm_name=inv.firm_name,
                    linkedin_url=inv.linkedin_url,
                    response_rate_lifetime=(
                        float(inv.response_rate_lifetime)
                        if inv.response_rate_lifetime is not None
                        else None
                    ),
                ),
            )
        )
    return items


@router.get("/submissions/{submission_id}/scoring", response_model=FounderSubmissionStatus)
async def get_private_scoring(
    submission_id: uuid.UUID,
    founder: User = Depends(get_current_founder),
    session: AsyncSession = Depends(get_session),
) -> FounderSubmissionStatus:
    """Founder's *private* view of their submission — visible regardless of
    publish state. Includes ledger history and the latest tier (if scored)."""
    submission = (
        await session.execute(
            select(Submission).where(
                Submission.id == submission_id,
                Submission.founder_id == founder.id,
            )
        )
    ).scalar_one_or_none()
    if submission is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Submission not found")

    ledger = (
        await session.execute(
            select(SubmissionLedger)
            .where(SubmissionLedger.submission_id == submission.id)
            .order_by(SubmissionLedger.created_at.asc())
        )
    ).scalars().all()
    startup = (
        await session.execute(select(Startup).where(Startup.id == submission.startup_id))
    ).scalar_one()

    return FounderSubmissionStatus(
        submission_id=submission.id,
        startup_id=submission.startup_id,
        state=submission.state,
        submitted_at=submission.submitted_at,
        scored_at=submission.scored_at,
        published_at=submission.published_at,
        tier=startup.published_tier,
        ledger=[
            {
                "from_state": e.from_state,
                "to_state": e.to_state,
                "actor": e.actor,
                "reason": e.reason,
                "created_at": e.created_at.isoformat(),
            }
            for e in ledger
        ],
    )


@router.post("/submissions/{submission_id}/appeal")
async def appeal_submission(
    submission_id: uuid.UUID,
    founder: User = Depends(get_current_founder),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Hardening Rule 2: one re-evaluation per submission, different judge model.

    Re-runs the scoring pipeline on the same artifacts; the orchestrator (UND-039)
    is responsible for selecting a *different* judge model from the original
    run. We only validate state and write an append-only ledger entry here.
    """
    submission = (
        await session.execute(
            select(Submission).where(
                Submission.id == submission_id,
                Submission.founder_id == founder.id,
            )
        )
    ).scalar_one_or_none()
    if submission is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Submission not found")
    if submission.state not in ("AWAITING_PUBLISH", "COMPLETE", "FAILED"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot appeal in state {submission.state}",
        )

    # Enforce one-shot: look for a prior "appeal_requested" ledger entry.
    prior = (
        await session.execute(
            select(SubmissionLedger).where(
                SubmissionLedger.submission_id == submission.id,
                SubmissionLedger.to_state == "APPEAL_QUEUED",
            )
        )
    ).first()
    if prior is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Appeal already used for this submission",
        )

    old_state = submission.state
    submission.state = "APPEAL_QUEUED"
    session.add(
        SubmissionLedger(
            submission_id=submission.id,
            from_state=old_state,
            to_state="APPEAL_QUEUED",
            actor="founder",
            reason="founder requested one-shot re-evaluation",
        )
    )
    await session.commit()
    return {"submission_id": str(submission.id), "state": submission.state}


@router.post("/submissions/{submission_id}/refund")
async def request_refund(
    submission_id: uuid.UUID,
    founder: User = Depends(get_current_founder),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Hardening Rule 3: on TIMEOUT/FAILED/REJECTED-by-system, auto-refund the
    identity try. Founder can also request explicitly; the system also runs a
    scheduled sweep (UND-082).
    """
    submission = (
        await session.execute(
            select(Submission).where(
                Submission.id == submission_id,
                Submission.founder_id == founder.id,
            )
        )
    ).scalar_one_or_none()
    if submission is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Submission not found")
    if submission.state not in ("TIMEOUT", "FAILED"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Refunds only granted for TIMEOUT or system FAILED state",
        )

    refunded = (
        await session.execute(
            select(SubmissionLedger).where(
                SubmissionLedger.submission_id == submission.id,
                SubmissionLedger.to_state == "REFUNDED",
            )
        )
    ).first()
    if refunded is not None:
        return {"already_refunded": True}

    session.add(
        SubmissionLedger(
            submission_id=submission.id,
            from_state=submission.state,
            to_state="REFUNDED",
            actor="system",
            reason="identity try refunded (Hardening Rule 3)",
        )
    )
    submission.state = "REFUNDED"
    await session.commit()
    refund_eta = datetime.now(timezone.utc) + timedelta(minutes=5)
    return {"refunded_at": refund_eta.isoformat()}
