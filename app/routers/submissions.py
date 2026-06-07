"""Submissions router. Rule 3: full state machine + Rule 5: cost-capped pipeline."""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from typing import AsyncGenerator

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_session
from app.dependencies import get_current_founder
from app.models import (
    FounderIdentity,
    Startup,
    StartupState,
    Submission,
    SubmissionLedger,
    User,
)
from app.schemas import PublishDecisionReq, SubmissionCreateReq, SubmissionStatusResp

router = APIRouter(prefix="/submissions", tags=["submissions"])

# Maps submission state string → (progress_phase label, eta_seconds remaining)
_STATUS_PHASES: dict[str, tuple[str, int]] = {
    "QUEUED": ("queued", 900),
    "VALIDATING": ("validating", 600),
    "PROCESSING": ("processing", 420),
    "SCORING": ("scoring", 180),
    "AWAITING_PUBLISH": ("awaiting_publish", 60),
    "COMPLETE": ("complete", 0),
    "FAILED": ("failed", 0),
    "TIMEOUT": ("timeout", 0),
    "REJECTED": ("rejected", 0),
    "DISCARDED": ("discarded", 0),
}


def _ledger(submission_id: uuid.UUID, from_state: str | None, to_state: str, *, reason: str = "") -> SubmissionLedger:
    return SubmissionLedger(
        submission_id=submission_id,
        from_state=from_state,
        to_state=to_state,
        actor="system",
        reason=reason,
    )


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_submission(
    req: SubmissionCreateReq,
    founder: User = Depends(get_current_founder),
    session: AsyncSession = Depends(get_session),
) -> dict:
    # Ensure founder has a verified identity
    identity = (
        await session.execute(
            select(FounderIdentity).where(
                FounderIdentity.user_id == founder.id,
                FounderIdentity.verified_at.is_not(None),
            )
        )
    ).scalar_one_or_none()
    if identity is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Identity not verified. Complete KYC first.",
        )

    # Rule 1: 2 tries per 90 days
    ninety_days_ago = datetime.now(timezone.utc) - timedelta(days=90)
    identity_ids = (
        await session.execute(
            select(FounderIdentity.id).where(
                FounderIdentity.rate_limit_hash == identity.rate_limit_hash
            )
        )
    ).scalars().all()

    # Rule 3: timed-out / DLQ'd / refunded submissions don't consume a try.
    # A REJECTED submission (injection / junk) *does* consume one (Rule 7).
    count = (
        await session.execute(
            select(func.count())
            .select_from(Submission)
            .where(
                Submission.identity_id.in_(identity_ids),
                Submission.submitted_at >= ninety_days_ago,
                Submission.state.notin_(["TIMEOUT", "FAILED", "REFUNDED"]),
            )
        )
    ).scalar_one()
    if count >= 2:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit: 2 submission tries per 90 days.",
        )

    # Verify startup belongs to this founder and is in a submittable state
    startup = (
        await session.execute(
            select(Startup).where(
                Startup.id == req.startup_id,
                Startup.founder_id == founder.id,
            )
        )
    ).scalar_one_or_none()
    if startup is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Startup not found")
    if startup.state not in (StartupState.PROFILE_COMPLETE, StartupState.DRAFT):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Startup is in state {startup.state.value}, cannot submit.",
        )

    # Payment gate (Rule §12: ₹199 Founders Club fee). When the gateway is
    # disabled (dev), auto-mark paid so the pipeline runs end-to-end. When
    # enabled, `paid` flips only on a signature-verified Razorpay webhook and
    # the pipeline driver refuses to claim unpaid submissions.
    from app.config import settings

    paid = not settings.PAYMENTS_ENABLED

    submission = Submission(
        startup_id=req.startup_id,
        founder_id=founder.id,
        identity_id=identity.id,
        state="QUEUED",
        paid=paid,
    )
    session.add(submission)
    await session.flush()

    session.add(_ledger(submission.id, None, "QUEUED", reason="founder_submitted"))
    startup.state = StartupState.SUBMISSION_QUEUED
    startup.current_submission_id = submission.id

    await session.commit()
    await session.refresh(submission)
    return {
        "id": str(submission.id),
        "state": submission.state,
        "paid": submission.paid,
        "payment_required": settings.PAYMENTS_ENABLED and not submission.paid,
        "gate_fee_inr": settings.GATE_FEE_INR,
    }


@router.post("/{submission_id}/upload-url")
async def get_upload_url(
    submission_id: uuid.UUID,
    kind: str,
    filename: str,
    content_type: str = "application/octet-stream",
    founder: User = Depends(get_current_founder),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """UND-071: returns a presigned R2 URL the browser can PUT to directly.

    `kind` is 'doc' (POI PDF) or 'video' (45s pitch). Server validates kind
    + ownership, then signs the URL. The actual upload bytes never traverse
    our API tier.
    """
    from app.services.r2_upload import presign_upload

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
    if kind not in ("doc", "video"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="kind must be 'doc' or 'video'",
        )
    presigned = presign_upload(
        kind=kind,  # type: ignore[arg-type]
        submission_id=submission.id,
        filename=filename,
        content_type=content_type,
    )
    if kind == "video":
        submission.video_r2_key = presigned["object_key"]
    else:
        submission.doc_r2_key = presigned["object_key"]
    await session.commit()
    return presigned


@router.get("/{submission_id}/status", response_model=SubmissionStatusResp)
async def get_submission_status(
    submission_id: uuid.UUID,
    founder: User = Depends(get_current_founder),
    session: AsyncSession = Depends(get_session),
) -> dict:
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

    phase, eta = _STATUS_PHASES.get(submission.state, ("unknown", 0))
    return {"id": submission.id, "state": submission.state, "eta_seconds": eta, "progress_phase": phase}


@router.get("/{submission_id}/status/stream")
async def stream_submission_status(
    submission_id: uuid.UUID,
    founder: User = Depends(get_current_founder),
    session: AsyncSession = Depends(get_session),
) -> StreamingResponse:
    """UND-109: long-lived SSE stream.

    Polls the submission row every 5s and emits an event whenever the state
    changes. Closes when the submission reaches a terminal state or the
    client disconnects. 15-minute hard ceiling so we don't pile up zombie
    connections.
    """
    # Authorize once up-front; if not allowed, fail fast with a normal HTTP error.
    initial = (
        await session.execute(
            select(Submission).where(
                Submission.id == submission_id,
                Submission.founder_id == founder.id,
            )
        )
    ).scalar_one_or_none()
    if initial is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Submission not found")

    terminal_states = {"COMPLETE", "FAILED", "TIMEOUT", "REJECTED", "DISCARDED", "REFUNDED"}
    poll_interval = 5
    max_iterations = (15 * 60) // poll_interval  # 15 minutes

    async def _events() -> AsyncGenerator[str, None]:
        last_state: str | None = None
        for _ in range(max_iterations):
            sub = (
                await session.execute(
                    select(Submission).where(Submission.id == submission_id)
                )
            ).scalar_one_or_none()
            if sub is None:
                yield 'event: error\ndata: {"detail":"Submission not found"}\n\n'
                return
            if sub.state != last_state:
                phase, eta = _STATUS_PHASES.get(sub.state, ("unknown", 0))
                yield (
                    f'event: status\n'
                    f'data: {{"state":"{sub.state}","eta_seconds":{eta},'
                    f'"progress_phase":"{phase}"}}\n\n'
                )
                last_state = sub.state
            if sub.state in terminal_states:
                return
            # Heartbeat keeps proxies (Cloudflare/nginx) from killing the connection.
            yield ": heartbeat\n\n"
            await asyncio.sleep(poll_interval)

    return StreamingResponse(_events(), media_type="text/event-stream")


@router.post("/{submission_id}/publish")
async def publish_submission(
    submission_id: uuid.UUID,
    req: PublishDecisionReq,
    founder: User = Depends(get_current_founder),
    session: AsyncSession = Depends(get_session),
) -> dict:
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
    if submission.state != "AWAITING_PUBLISH":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Submission must be in AWAITING_PUBLISH state (currently {submission.state})",
        )

    now = datetime.now(timezone.utc)
    old_state = submission.state

    startup = (
        await session.execute(select(Startup).where(Startup.id == submission.startup_id))
    ).scalar_one_or_none()

    if req.publish:
        submission.state = "COMPLETE"
        submission.published_at = now
        if startup:
            startup.state = StartupState.PUBLISHED
            startup.published_at = now
        session.add(_ledger(submission.id, old_state, "COMPLETE", reason="founder_published"))
    else:
        submission.state = "DISCARDED"
        if startup:
            startup.state = StartupState.HIDDEN
        session.add(_ledger(submission.id, old_state, "DISCARDED", reason="founder_hidden"))

    await session.commit()

    # Bust the feed cache so the new state propagates immediately.
    if startup is not None:
        from app.services import feed_cache as _feed_cache
        from app.services import redis_cache as _redis_cache
        await _feed_cache.invalidate(startup.id)
        await _redis_cache.invalidate_feed_listings()
        if startup.slug:
            await _redis_cache.invalidate_startup(startup.slug)
    return {
        "message": "Published" if req.publish else "Hidden",
        "state": submission.state,
        "published_at": submission.published_at.isoformat() if submission.published_at else None,
    }


@router.post("/{submission_id}/appeal")
async def appeal_submission(
    submission_id: uuid.UUID,
    founder: User = Depends(get_current_founder),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """One-shot re-evaluation (Hardening Rule 2).

    A scored submission can be appealed exactly once. The re-run uses a
    *different* judge model than the original (Sonnet ↔ Gemini Pro); the
    pipeline driver re-orchestrates the sub-agents and re-runs the 3-run
    consensus. The single-appeal cap is enforced by an append-only
    `appeal_requested` marker in `submission_ledger`.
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
    if submission.scored_at is None or submission.state not in {"AWAITING_PUBLISH", "COMPLETE", "DISCARDED"}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Only a scored submission can be appealed (currently {submission.state}).",
        )

    prior_appeals = (
        await session.execute(
            select(func.count())
            .select_from(SubmissionLedger)
            .where(
                SubmissionLedger.submission_id == submission_id,
                SubmissionLedger.reason == "appeal_requested",
            )
        )
    ).scalar_one()
    if prior_appeals >= 1:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This submission has already used its one re-evaluation appeal.",
        )

    now = datetime.now(timezone.utc)
    old_state = submission.state

    # Reset scoring state and re-enter the pipeline at PROCESSING. The driver
    # re-runs the sub-agents + the 3-run judge consensus with a different model.
    submission.state = "PROCESSING"
    submission.processing_started_at = now
    submission.attempts = 0
    submission.next_attempt_at = None
    submission.published_tier = None
    submission.scored_at = None
    submission.published_at = None

    startup = (
        await session.execute(select(Startup).where(Startup.id == submission.startup_id))
    ).scalar_one_or_none()
    if startup is not None:
        startup.published_tier = None
        startup.state = StartupState.SCORING

    session.add(
        SubmissionLedger(
            submission_id=submission.id,
            from_state=old_state,
            to_state="PROCESSING",
            actor="user",
            reason="appeal_requested",
        )
    )
    await session.commit()
    return {"message": "Appeal accepted; submission re-queued for re-evaluation.", "state": submission.state}
