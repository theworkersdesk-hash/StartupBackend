"""Submission pipeline driver (Hardening Rule 3 — full failure semantics).

This is the piece that was missing: it connects the ``submissions`` queue to
the ``workers/`` scoring pipeline and drives every submission through the
state machine:

    QUEUED → VALIDATING → PROCESSING → SCORING → AWAITING_PUBLISH

Terminal states: ``COMPLETE`` (founder published), ``DISCARDED`` (founder
hid), ``REJECTED`` (prompt-injection / junk — consumes the identity try),
``FAILED`` (DLQ after 3 retries — refunds the try), ``TIMEOUT`` (60-min hard
ceiling — refunds the try).

Phase-1 transport is the in-process scheduler, not pgmq: ``run_pipeline_tick``
is registered as a cron job and claims a batch of due submissions every few
seconds using ``FOR UPDATE SKIP LOCKED`` (a Postgres-backed queue in the same
spirit as pgmq, with no extra extension). When throughput justifies it, the
same ``run_pipeline_tick`` lifts into a dedicated ``workers`` process verbatim.

Every transition writes one append-only row to ``submission_ledger``. The
budget allocator (Rule 5) caps spend per submission at $0.50. The judge's
3-run consensus (Rule 2) decides the tier; disagreement is parked for admin
review and never auto-published.
"""
from __future__ import annotations

import logging
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    AdminReviewQueue,
    Startup,
    StartupState,
    Submission,
    SubmissionLedger,
    Tier,
)

logger = logging.getLogger(__name__)

# Make the sibling `workers/` package importable from inside the API process.
# (workers/common.py does the mirror — it puts backend/ on the path.)
_REPO_ROOT = Path(__file__).resolve().parents[3]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

# State machine vocabulary — keep in sync with workers/common.py.
ACTIVE_STATES = ("QUEUED", "VALIDATING", "PROCESSING", "SCORING")
TERMINAL_STATES = {"COMPLETE", "FAILED", "TIMEOUT", "REJECTED", "DISCARDED", "REFUNDED"}
# States that do NOT consume an identity try (Rule 3 timeout/DLQ refund). A
# REJECTED submission (injection / junk) DOES consume the try (Rule 7).
REFUNDED_STATES = {"TIMEOUT", "FAILED", "REFUNDED"}

RETRY_BACKOFF_SECONDS = (60, 5 * 60, 30 * 60)
MAX_ATTEMPTS = 3
HARD_TIMEOUT_SECONDS = 60 * 60
MAX_USD = Decimal("0.50")

# Sentinel far-future timestamp used to park a submission that needs admin
# action (judge disagreement) so the poller stops re-claiming it. An admin
# reclassify endpoint clears it.
_PARK_FOREVER = timedelta(days=3650)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _ledger(
    submission_id: Any,
    from_state: str | None,
    to_state: str,
    *,
    reason: str,
    actor: str = "system",
    extra: dict | None = None,
) -> SubmissionLedger:
    return SubmissionLedger(
        submission_id=submission_id,
        from_state=from_state,
        to_state=to_state,
        actor=actor,
        reason=reason,
        extra=extra,
    )


def _source_text(startup: Startup) -> str:
    """The text we validate + score on.

    In production this is the OCR output of the uploaded Proof-of-Innovation
    PDF (workers/ingestion). In Phase-1 dev, where no real document store is
    wired, we fall back to the founder's structured profile text — which is
    real user-submitted content and therefore a legitimate target for the
    Rule-7 injection scan.
    """
    parts = [
        startup.name,
        startup.tagline,
        startup.description,
        startup.problem,
        startup.solution,
    ]
    return "\n".join(p for p in parts if p)


def _build_extraction(startup: Startup) -> dict[str, Any]:
    return {
        "name": startup.name,
        "tagline": startup.tagline or "",
        "description": startup.description or "",
        "problem": startup.problem or "",
        "solution": startup.solution or "",
        "primary_bucket": startup.primary_bucket or "",
        "stage": startup.stage.value if startup.stage else "",
    }


# ---- per-stage advance --------------------------------------------------

async def _set_state(
    session: AsyncSession,
    submission: Submission,
    to_state: str,
    *,
    reason: str,
    extra: dict | None = None,
) -> None:
    from_state = submission.state
    submission.state = to_state
    submission.last_error = None
    submission.next_attempt_at = None
    session.add(_ledger(submission.id, from_state, to_state, reason=reason, extra=extra))


async def _enqueue_admin_review(session: AsyncSession, *, target_type: str, target_id: Any, notes: str) -> None:
    session.add(
        AdminReviewQueue(
            target_type=target_type,
            target_id=target_id,
            state="PENDING",
            notes=notes,
        )
    )


async def _terminal_failure(
    session: AsyncSession,
    submission: Submission,
    *,
    to_state: str,
    reason: str,
) -> None:
    """Move to a terminal failure state and update the linked startup."""
    from_state = submission.state
    submission.state = to_state
    submission.next_attempt_at = None
    session.add(_ledger(submission.id, from_state, to_state, reason=reason))
    startup = (
        await session.execute(select(Startup).where(Startup.id == submission.startup_id))
    ).scalar_one_or_none()
    if startup is not None and to_state == "REJECTED":
        startup.state = StartupState.REJECTED


async def _process_one(session: AsyncSession, submission: Submission) -> None:
    """Drive a single submission as far as it can go in one tick.

    Raises nothing — all failures are translated into ledger states. The
    caller commits.
    """
    # Lazy import so the worker package (which imports app.*) doesn't create an
    # import cycle at module load.
    from workers.common import BudgetExceeded, InjectionDetected
    from workers.ingestion.main import detect_injection, scan_anomalies
    from workers.judge.main import adjudicate
    from workers.orchestrator.main import orchestrate

    now = _now()
    startup = (
        await session.execute(select(Startup).where(Startup.id == submission.startup_id))
    ).scalar_one_or_none()
    if startup is None:
        await _terminal_failure(session, submission, to_state="FAILED", reason="startup_missing")
        return

    sid = str(submission.id)
    text = _source_text(startup)
    extraction = _build_extraction(startup)

    try:
        # QUEUED → VALIDATING (Rule 7: injection + anomaly scan before anything else)
        if submission.state == "QUEUED":
            if submission.processing_started_at is None:
                submission.processing_started_at = now
            anomalies = scan_anomalies(text, page_metadata=[])
            if anomalies:
                raise InjectionDetected(f"anomalies: {anomalies}")
            injection_score = await detect_injection(text)
            if injection_score >= 0.85:
                raise InjectionDetected(f"injection_score={injection_score:.2f}")
            await _set_state(session, submission, "VALIDATING", reason="ingestion_ok")

        # VALIDATING → PROCESSING (Rule 5: cheap pre-filter gate before LLM spend)
        if submission.state == "VALIDATING":
            from app.services.prefilter import check_text_quality

            decision = check_text_quality(
                name=startup.name,
                description=startup.description,
                problem=startup.problem,
                solution=startup.solution,
            )
            if not decision.pass_:
                # Junk consumes the try — published in ToS, makes spam costly.
                await _terminal_failure(
                    session, submission, to_state="REJECTED",
                    reason=f"prefilter:{','.join(decision.reasons)}",
                )
                return
            await _set_state(session, submission, "PROCESSING", reason="prefilter_pass")

        # PROCESSING → SCORING (Rule 5: fan-out 5 sub-agents under the budget cap)
        if submission.state == "PROCESSING":
            dimension_results = await orchestrate(sid, extraction)
            submission._dimension_results = dimension_results  # type: ignore[attr-defined]
            await _set_state(session, submission, "SCORING", reason="sub_agents_complete")
        else:
            dimension_results = getattr(submission, "_dimension_results", None)
            if dimension_results is None and submission.state == "SCORING":
                dimension_results = await orchestrate(sid, extraction)

        # SCORING → AWAITING_PUBLISH (Rule 2: 3-run consensus, modal tier ≥ 2/3)
        if submission.state == "SCORING":
            decision = await adjudicate(sid, dimension_results)
            await _persist_scoring(session, submission, decision)

            if decision.needs_human_review or decision.modal_tier is None:
                await _enqueue_admin_review(
                    session,
                    target_type="judge_disagreement",
                    target_id=submission.id,
                    notes="3-run judge consensus failed (<2/3 agreement); manual tier required.",
                )
                # Park so the poller stops re-claiming until an admin resolves it.
                submission.next_attempt_at = now + _PARK_FOREVER
                submission.last_error = "judge_disagreement"
                session.add(
                    _ledger(submission.id, "SCORING", "SCORING", reason="judge_disagreement_admin_review")
                )
                return

            tier = Tier(decision.modal_tier)
            submission.published_tier = tier
            submission.scored_at = now
            startup.published_tier = tier
            startup.scored_at = now
            startup.state = StartupState.AWAITING_PUBLISH
            await _set_state(
                session, submission, "AWAITING_PUBLISH",
                reason=f"consensus_tier={tier.value}",
                extra={"agreement": decision.agreement},
            )

    except InjectionDetected as exc:
        # Rule 7: detected injection → REJECTED, identity try consumed.
        await _terminal_failure(session, submission, to_state="REJECTED", reason=f"injection:{exc}")
    except BudgetExceeded as exc:
        # Rule 5: cost cap blown → DLQ. Refunds the try (system-side cap, not founder fault).
        await _terminal_failure(session, submission, to_state="FAILED", reason=f"budget_exceeded:{exc}")
    except Exception as exc:  # noqa: BLE001 — transient stage failure → retry/backoff
        await _handle_transient(session, submission, exc)


async def _handle_transient(session: AsyncSession, submission: Submission, exc: Exception) -> None:
    submission.attempts = (submission.attempts or 0) + 1
    submission.last_error = f"{type(exc).__name__}: {exc}"[:500]
    if submission.attempts >= MAX_ATTEMPTS:
        # DLQ after 3 attempts (Rule 3). Refunds the try.
        await _terminal_failure(
            session, submission, to_state="FAILED",
            reason=f"dlq_after_{submission.attempts}_attempts:{submission.last_error}",
        )
        logger.error("submission=%s → DLQ after %d attempts", submission.id, submission.attempts)
        return
    delay = RETRY_BACKOFF_SECONDS[min(submission.attempts - 1, len(RETRY_BACKOFF_SECONDS) - 1)]
    submission.next_attempt_at = _now() + timedelta(seconds=delay)
    session.add(
        _ledger(
            submission.id, submission.state, submission.state,
            reason=f"retry_{submission.attempts}_in_{delay}s:{submission.last_error}",
        )
    )
    logger.warning(
        "submission=%s stage=%s attempt=%d retry in %ds",
        submission.id, submission.state, submission.attempts, delay,
    )


async def _persist_scoring(session: AsyncSession, submission: Submission, decision: Any) -> None:
    """Best-effort write of the 3 scoring runs + tier decision to Mongo.

    Mongo is not part of the SQL transaction and may be absent in unit tests;
    failures here must never block the SQL state machine.
    """
    try:
        from app.services import mongo_repo

        sid = str(submission.id)
        runs_considered: list[int] = []
        for run in decision.runs:
            runs_considered.append(run.run_index)
            await mongo_repo.write_scoring_run(
                {
                    "submission_id": sid,
                    "run_index": run.run_index,
                    "judge_model": run.judge_model,
                    "rubric": run.rubric,
                    "tier": run.tier,
                    "tokens_in": run.tokens_in,
                    "tokens_out": run.tokens_out,
                    "cost_usd": float(run.cost_usd),
                }
            )
        await mongo_repo.write_tier_decision(
            submission_id=sid,
            modal_tier=decision.modal_tier or "",
            agreement=decision.agreement,
            runs_considered=runs_considered,
            needs_human_review=decision.needs_human_review,
            rubric_consensus=decision.runs[0].rubric if decision.runs else {},
        )
    except Exception:  # noqa: BLE001
        logger.warning("submission=%s: mongo scoring write skipped (unavailable)", submission.id)


# ---- timeout sweep ------------------------------------------------------

async def sweep_timeouts(session: AsyncSession) -> int:
    """Move submissions past the 60-min hard ceiling to TIMEOUT (Rule 3).

    Returns the number of submissions timed out. The TIMEOUT state is in
    REFUNDED_STATES, so the compensating refund of the identity try is
    automatic (it stops counting against the 2-per-90-days cap).
    """
    cutoff = _now() - timedelta(seconds=HARD_TIMEOUT_SECONDS)
    rows = (
        await session.execute(
            select(Submission).where(
                Submission.state.in_(ACTIVE_STATES),
                Submission.processing_started_at.is_not(None),
                Submission.processing_started_at < cutoff,
            )
        )
    ).scalars().all()
    for sub in rows:
        from_state = sub.state
        sub.state = "TIMEOUT"
        sub.next_attempt_at = None
        session.add(
            _ledger(sub.id, from_state, "TIMEOUT", reason="hard_timeout_60min_refund")
        )
        logger.error("submission=%s timed out after 60min (refunded)", sub.id)
    return len(rows)


# ---- claim + tick -------------------------------------------------------

async def _claim_due(session: AsyncSession, *, limit: int) -> list[Submission]:
    now = _now()
    stmt = (
        select(Submission)
        .where(
            Submission.state.in_(ACTIVE_STATES),
            Submission.paid.is_(True),
            (Submission.next_attempt_at.is_(None)) | (Submission.next_attempt_at <= now),
        )
        .order_by(Submission.submitted_at)
        .limit(limit)
    )
    # Postgres: lock the claimed rows so a second poller can't double-process.
    # SQLite (tests) silently ignores the locking clause.
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update(skip_locked=True)
    return list((await session.execute(stmt)).scalars().all())


async def run_pipeline_tick(session: AsyncSession, *, batch: int = 5) -> None:
    """Scheduler entrypoint: sweep timeouts, then process a batch of due work.

    Registered as a cron job in ``app.services.scheduler``. Each due
    submission is advanced as far as it can go and committed independently so
    one failure can't roll back another's progress.
    """
    timed_out = await sweep_timeouts(session)
    if timed_out:
        await session.commit()

    claimed = await _claim_due(session, limit=batch)
    if not claimed:
        return
    logger.info("pipeline tick: claimed %d submission(s)", len(claimed))
    for submission in claimed:
        try:
            await _process_one(session, submission)
            await session.commit()
        except Exception:  # noqa: BLE001 — never let one bad row kill the tick
            logger.exception("submission=%s: unhandled pipeline error", submission.id)
            await session.rollback()
