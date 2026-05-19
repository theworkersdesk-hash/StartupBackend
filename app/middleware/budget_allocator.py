"""Budget allocator. Hardening Rule 5: every LLM call goes through here.

Usage:

    async with BudgetAllocator(session, submission_id=sid, max_usd=Decimal("0.50")) as alloc:
        text = await alloc.call(
            model="claude-haiku-4-5",
            prompt=prompt,
            stage="bucket_classifier",
            client=anthropic_client,
        )

Cap enforcement happens *before* the call (estimate) and *after* (actual). If
the actual cost would push cumulative spend over `max_usd`, BudgetExceeded is
raised and the row is still written to cost_ledger so the audit trail is
complete.
"""
from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Optional, Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import CostLedger

logger = logging.getLogger(__name__)

# Per-million-token USD prices. Update as providers change pricing.
MODEL_PRICES: dict[str, tuple[Decimal, Decimal]] = {
    "claude-haiku-4-5":   (Decimal("0.80"),  Decimal("4.00")),
    "claude-sonnet-4-6":  (Decimal("3.00"),  Decimal("15.00")),
    "gemini-2-5-flash":   (Decimal("0.30"),  Decimal("2.50")),
    "gemini-2-5-pro":     (Decimal("1.25"),  Decimal("10.00")),
}


class BudgetExceeded(Exception):
    pass


@dataclass
class LLMResponse:
    text: str
    tokens_in: int
    tokens_out: int


class LLMClient(Protocol):
    async def complete(self, *, model: str, prompt: str, max_tokens: int) -> LLMResponse:
        ...


def estimate_cost(model: str, tokens_in: int, tokens_out: int) -> Decimal:
    p_in, p_out = MODEL_PRICES[model]
    return (p_in * Decimal(tokens_in) + p_out * Decimal(tokens_out)) / Decimal(1_000_000)


class BudgetAllocator:
    def __init__(
        self,
        session: AsyncSession,
        *,
        submission_id: Optional[uuid.UUID] = None,
        classification_id: Optional[uuid.UUID] = None,
        max_usd: Decimal,
    ) -> None:
        if (submission_id is None) == (classification_id is None):
            raise ValueError("provide exactly one of submission_id / classification_id")
        self.session = session
        self.submission_id = submission_id
        self.classification_id = classification_id
        self.max_usd = max_usd
        self._spent: Decimal = Decimal("0")

    async def __aenter__(self) -> "BudgetAllocator":
        # Re-hydrate any cost already recorded for this id so retries respect the cap.
        ledger_filter = (
            CostLedger.submission_id == self.submission_id
            if self.submission_id is not None
            else CostLedger.classification_id == self.classification_id
        )
        rows = (await self.session.execute(select(CostLedger.cost_usd).where(ledger_filter))).all()
        self._spent = sum((r.cost_usd for r in rows), Decimal("0"))
        return self

    async def __aexit__(self, *_: Any) -> None:
        return None

    @property
    def spent(self) -> Decimal:
        return self._spent

    async def call(
        self,
        *,
        model: str,
        prompt: str,
        stage: str,
        client: LLMClient,
        max_tokens: int = 1024,
    ) -> str:
        if model not in MODEL_PRICES:
            raise ValueError(f"unknown model {model!r} — add to MODEL_PRICES first")

        # Pessimistic upfront estimate uses ~4 chars/token.
        est_in = max(1, len(prompt) // 4)
        est_out = max_tokens
        est_cost = estimate_cost(model, est_in, est_out)
        if self._spent + est_cost > self.max_usd:
            raise BudgetExceeded(
                f"estimate {est_cost} would exceed cap {self.max_usd} (already spent {self._spent})"
            )

        resp = await client.complete(model=model, prompt=prompt, max_tokens=max_tokens)
        actual_cost = estimate_cost(model, resp.tokens_in, resp.tokens_out)

        # Always write the ledger row, even if we exceed.
        self.session.add(
            CostLedger(
                submission_id=self.submission_id,
                classification_id=self.classification_id,
                stage=stage,
                model=model,
                tokens_in=resp.tokens_in,
                tokens_out=resp.tokens_out,
                cost_usd=actual_cost,
            )
        )
        await self.session.flush()

        self._spent += actual_cost
        if self._spent > self.max_usd:
            logger.error(
                "BUDGET EXCEEDED stage=%s model=%s spent=%s cap=%s",
                stage, model, self._spent, self.max_usd,
            )
            raise BudgetExceeded(
                f"actual {actual_cost} pushed total to {self._spent}, cap {self.max_usd}"
            )
        return resp.text
