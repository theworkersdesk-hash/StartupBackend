"""Pre-filter gate (UND-048, Hardening Rule 5).

Cheap, deterministic checks that run *before* any LLM call to drop obviously
junk submissions. Designed to keep ~$0.50/submission cap intact when the
funnel hits unexpected volume.

Returns a `PreFilterDecision` with a `pass_` bool and a `reasons` list. The
orchestrator (UND-039) consults this before kicking off ingestion.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class PreFilterDecision:
    pass_: bool
    reasons: list[str] = field(default_factory=list)


_MIN_TEXT_CHARS = 200
_MAX_TEXT_CHARS = 50_000
_BANNED_TOKENS = (
    "lorem ipsum",
    "<<insert",
    "<<replace",
    "todo:",
    "test test test",
)


def check_text_quality(*, name: str, description: str | None, problem: str | None, solution: str | None) -> PreFilterDecision:
    reasons: list[str] = []
    body = "\n".join(p or "" for p in (description, problem, solution))
    length = len(body.strip())

    if not name or len(name) < 2:
        reasons.append("startup_name_too_short")
    if length < _MIN_TEXT_CHARS:
        reasons.append("description_below_min")
    if length > _MAX_TEXT_CHARS:
        reasons.append("description_exceeds_max")
    low = body.lower()
    for token in _BANNED_TOKENS:
        if token in low:
            reasons.append(f"banned_token:{token}")

    return PreFilterDecision(pass_=not reasons, reasons=reasons)


def check_duplicate(*, existing_slugs: set[str], proposed_slug: str) -> PreFilterDecision:
    """O(1) duplicate-slug check. The orchestrator usually pre-builds the set."""
    if proposed_slug in existing_slugs:
        return PreFilterDecision(pass_=False, reasons=["duplicate_slug"])
    return PreFilterDecision(pass_=True)
