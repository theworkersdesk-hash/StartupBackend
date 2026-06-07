"""In-process async scheduler.

Plain `asyncio` task loop — no Celery, no APScheduler, no Kafka. Each job is a
coroutine `(session: AsyncSession) -> None`. The scheduler opens a session per
tick, runs the job, commits, and goes back to sleep.

This is deliberately simple: for Phase 1 throughput one API replica handling
the crons in-process is fine. When we scale out we'll lift this into a
dedicated `workers/scheduler` process (see repo §4) — same job functions,
different host.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncSession

from app.database import async_session_maker

logger = logging.getLogger(__name__)

JobFn = Callable[[AsyncSession], Awaitable[None]]


@dataclass
class Job:
    name: str
    fn: JobFn
    interval_seconds: int
    initial_delay_seconds: int = 0


class Scheduler:
    def __init__(self) -> None:
        self._jobs: list[Job] = []
        self._tasks: list[asyncio.Task] = []
        self._stopping = asyncio.Event()

    def register(self, job: Job) -> None:
        self._jobs.append(job)

    async def start(self) -> None:
        for job in self._jobs:
            self._tasks.append(asyncio.create_task(self._run_job(job), name=f"sched:{job.name}"))
        logger.info("scheduler started with %d job(s)", len(self._jobs))

    async def stop(self) -> None:
        self._stopping.set()
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            try:
                await t
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        self._tasks.clear()
        logger.info("scheduler stopped")

    async def _run_job(self, job: Job) -> None:
        if job.initial_delay_seconds:
            try:
                await asyncio.wait_for(self._stopping.wait(), timeout=job.initial_delay_seconds)
                return
            except asyncio.TimeoutError:
                pass

        while not self._stopping.is_set():
            started = datetime.now(timezone.utc)
            try:
                async with async_session_maker() as session:
                    await job.fn(session)
                    await session.commit()
                logger.info(
                    "job=%s ok elapsed=%.2fs",
                    job.name,
                    (datetime.now(timezone.utc) - started).total_seconds(),
                )
            except Exception:  # noqa: BLE001
                logger.exception("job=%s failed", job.name)
            try:
                await asyncio.wait_for(self._stopping.wait(), timeout=job.interval_seconds)
                return
            except asyncio.TimeoutError:
                continue


scheduler = Scheduler()


def register_default_jobs() -> None:
    """Wire up the standard Phase-1 cron set.

    Idempotent: calling twice will register dupes, so only call once from the
    FastAPI lifespan.
    """
    from app.services import (
        connection_lifecycle,
        email_reverify,
        pipeline,
        reputation,
        retention,
    )

    # UND-039 — submission pipeline driver: claims QUEUED→SCORING submissions
    # and drives them to AWAITING_PUBLISH (Rule 3 state machine, Rule 2
    # consensus, Rule 5 cost cap). This is the Postgres-backed queue consumer.
    scheduler.register(
        Job(
            name="submission_pipeline",
            fn=pipeline.run_pipeline_tick,
            interval_seconds=10,
            initial_delay_seconds=5,
        )
    )

    # UND-082 — retention sweep: nullify expired video_r2_key
    scheduler.register(
        Job(
            name="retention_sweep",
            fn=retention.run_retention_sweep,
            interval_seconds=60 * 60,  # hourly
        )
    )

    # UND-051 — email re-verification: flag is_stale after 14d grace
    scheduler.register(
        Job(
            name="email_reverify_sweep",
            fn=email_reverify.run_email_reverify_sweep,
            interval_seconds=60 * 60 * 6,  # every 6h
        )
    )

    # UND-078 — connection lifecycle: 14-day NO_RESPONSE flip
    scheduler.register(
        Job(
            name="connection_lifecycle",
            fn=connection_lifecycle.run_connection_lifecycle,
            interval_seconds=60 * 30,  # every 30 min
        )
    )

    # UND-100 — investor reputation rollups
    scheduler.register(
        Job(
            name="reputation_rollup",
            fn=reputation.run_reputation_rollup,
            interval_seconds=60 * 60,  # hourly
        )
    )
