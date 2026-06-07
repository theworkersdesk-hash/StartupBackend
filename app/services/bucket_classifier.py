"""Bucket classifier service (PLAN_V5 §2).

Synchronous (from the user's POV) sector classifier called during the V5
founder signup Step 4. The *real* implementation is UND-095 and is on hold
until the third-party LLM key is provisioned — this module ships with a local
deterministic stub so the rest of the V5 flow is exercisable end-to-end.

Contract:
- Input: the 8 startup fields from signup Step 3.
- Output: primary bucket, up to 2 secondary buckets, confidence ∈ [0,1],
  reasoning string.
- Side effects: writes a `cost_ledger` row tagged `stage='bucket_classification'`
  *via the BudgetAllocator*; appends an audit row to `bucket_classification_log`;
  queues an `admin_review_queue` row if confidence < 0.5 or the LLM returned
  `OTHER` with low confidence.

Swap the stub for a real Anthropic/Gemini call by replacing
`_LocalStubClient.complete` with an HTTP client and registering an alias in
`MODEL_PRICES`.
"""
from __future__ import annotations

import json
import logging
import re
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.lib.buckets import BUCKETS, BUCKET_SET, normalize_bucket
from app.middleware.budget_allocator import BudgetAllocator, LLMResponse
from app.models import AdminReviewQueue, BucketClassificationLog, Startup

logger = logging.getLogger(__name__)

# UND-095: bumped to $0.01 per PLAN_V5 §2 once a real model is wired in.
MAX_CLASSIFICATION_USD = Decimal("0.01")
STUB_MODEL = "claude-haiku-4-5"  # registered in MODEL_PRICES


@dataclass
class BucketClassification:
    primary_bucket: str
    secondary_buckets: list[str]
    confidence: float
    reasoning: str


# ---- prompt construction -------------------------------------------------

_PROMPT_HEADER = (
    "You are a startup sector classifier. Given the startup details, return a "
    "JSON object with this shape:\n"
    '{"primary_bucket": "<bucket>", "secondary_buckets": ["<bucket>", ...], '
    '"confidence": <float>, "reasoning": "<one sentence>"}\n'
    f"Valid buckets: {', '.join(BUCKETS)}.\n"
    "Choose the primary that best captures the startup's core market.\n"
    "Add up to 2 secondary buckets only if the startup genuinely spans them.\n"
    "If unsure choose OTHER and explain.\n\n"
    "Startup details:\n"
)


def build_prompt(fields: dict) -> str:
    safe = {k: (v if v is None else str(v))[:1500] for k, v in fields.items()}
    return _PROMPT_HEADER + json.dumps(safe, ensure_ascii=False, indent=2)


# ---- deterministic local stub (UND-095 placeholder) ----------------------

_KEYWORDS: list[tuple[str, str]] = [
    (r"\bfintech|payment|lending|insur|wealth|neobank\b", "FINTECH"),
    (r"\bhealth|clinic|diagnos|patient|telemed|pharma|hospital\b", "HEALTHTECH"),
    (r"\bedtech|learn|tutor|education|school|university\b", "EDTECH"),
    (r"\bai\b|\bml\b|machine learning|llm|gen[- ]?ai|nlp|vision", "AI_ML_DATA"),
    (r"\bdev ?tool|infra|kubernetes|observability|ci/cd|developer\b", "DEVTOOLS_INFRA"),
    (r"\bsaas.*(?:enterprise|crm|erp)|enterprise.*saas\b", "SAAS_ENTERPRISE"),
    (r"\bsmb\b|small business|saas\b", "SAAS_SMB"),
    (r"\bconsumer|app for|social\b", "CONSUMER_INTERNET"),
    (r"\bd2c|ecommerce|e-commerce|shop|retail\b", "ECOMMERCE_D2C"),
    (r"\bclimate|carbon|sustain|green|renewable\b", "CLIMATE_SUSTAINABILITY"),
    (r"\bmobility|transport|ride|ev\b|electric vehicle\b", "MOBILITY_TRANSPORT"),
    (r"\blogistic|supply chain|warehouse|fleet\b", "LOGISTICS_SUPPLY_CHAIN"),
    (r"\bproptech|real estate|rental|housing\b", "PROPTECH_REALESTATE"),
    (r"\bagri|farm|crop\b", "AGRITECH"),
    (r"\bfood|restaurant|cloud kitchen|grocery\b", "FOODTECH"),
    (r"\bgaming|esports|stream|content creator\b", "GAMING_ENTERTAINMENT"),
    (r"\bweb3|blockchain|crypto|nft|defi\b", "WEB3_CRYPTO"),
    (r"\bhardware|iot|device|robot\b", "HARDWARE_IOT"),
    (r"\bbiotech|drug|gene|deep science\b", "BIOTECH_DEEPSCIENCE"),
    (r"\bmedia|news|podcast|content\b", "MEDIA_CONTENT"),
    (r"\bcyber|security|threat|firewall|soc\b", "CYBERSECURITY"),
    (r"\bhr\b|recruit|hiring|payroll|worktech\b", "HR_WORKTECH"),
    (r"\blegal|compliance|contract|gdpr\b", "LEGALTECH"),
]


class _LocalStubClient:
    """Deterministic keyword scorer. Replaced by a real LLM client in UND-095."""

    async def complete(self, *, model: str, prompt: str, max_tokens: int) -> LLMResponse:
        body = prompt.lower()
        scores: dict[str, int] = {}
        for pat, bucket in _KEYWORDS:
            if re.search(pat, body):
                scores[bucket] = scores.get(bucket, 0) + 1

        if not scores:
            chosen = "OTHER"
            secondary: list[str] = []
            confidence = 0.30
            reasoning = (
                "No recognisable sector keywords found. "
                "Defaulted to OTHER pending admin review."
            )
        else:
            ordered = sorted(scores.items(), key=lambda kv: -kv[1])
            chosen = ordered[0][0]
            secondary = [b for b, _ in ordered[1:3]]
            top = ordered[0][1]
            total = sum(scores.values())
            confidence = min(0.95, 0.55 + 0.10 * top + (0.0 if total == 0 else top / (2 * total)))
            reasoning = (
                f"Keyword matches favour {chosen.replace('_', ' ').title()}; "
                f"saw {top} signal(s)."
            )

        payload = {
            "primary_bucket": chosen,
            "secondary_buckets": secondary,
            "confidence": round(confidence, 2),
            "reasoning": reasoning,
        }
        text = json.dumps(payload)
        # Pretend ~150 tokens in / 60 tokens out to populate cost_ledger.
        return LLMResponse(text=text, tokens_in=150, tokens_out=60)


def _parse_response(text: str) -> BucketClassification:
    """Strict-parse the LLM JSON; raises on malformed payloads."""
    payload = json.loads(text)
    primary = normalize_bucket(payload["primary_bucket"])
    raw_secondary = payload.get("secondary_buckets") or []
    secondary = [normalize_bucket(b) for b in raw_secondary if b]
    secondary = [b for b in secondary if b != primary][:2]
    confidence = float(payload.get("confidence", 0.0))
    confidence = max(0.0, min(1.0, confidence))
    reasoning = str(payload.get("reasoning", ""))[:500]
    return BucketClassification(
        primary_bucket=primary,
        secondary_buckets=secondary,
        confidence=confidence,
        reasoning=reasoning,
    )


# ---- entrypoint ----------------------------------------------------------

async def classify_startup(
    session: AsyncSession,
    startup: Startup,
    *,
    fields: dict,
    client: Optional[object] = None,
) -> BucketClassification:
    """Classify, persist, and audit. Returns the chosen classification.

    On parse failure: retry once. On second failure: fall back to OTHER and
    enqueue admin review.
    On confidence < 0.5: enqueue admin review (founder is still shown the
    bucket marked as preliminary).
    """
    classification_id = uuid.uuid4()
    if client is None:
        from app.services.llm_client import get_default_client

        client = get_default_client()
    real_client = client or _LocalStubClient()
    prompt = build_prompt(fields)

    classification: Optional[BucketClassification] = None
    raw_text: str = ""
    async with BudgetAllocator(
        session,
        classification_id=classification_id,
        max_usd=MAX_CLASSIFICATION_USD,
    ) as alloc:
        for attempt in (1, 2):
            try:
                raw_text = await alloc.call(
                    model=STUB_MODEL,
                    prompt=prompt,
                    stage="bucket_classification",
                    client=real_client,  # type: ignore[arg-type]
                    max_tokens=200,
                )
                classification = _parse_response(raw_text)
                break
            except Exception as exc:  # pragma: no cover - rare
                logger.warning(
                    "bucket_classification attempt %d failed for startup=%s: %s",
                    attempt, startup.id, exc,
                )

    if classification is None:
        classification = BucketClassification(
            primary_bucket="OTHER",
            secondary_buckets=[],
            confidence=0.0,
            reasoning="Classifier failed; defaulted to OTHER for admin review.",
        )

    # Persist on the startup row.
    startup.primary_bucket = classification.primary_bucket
    startup.secondary_buckets = classification.secondary_buckets or None
    startup.bucket_confidence = Decimal(str(classification.confidence))

    # Append-only audit log.
    session.add(
        BucketClassificationLog(
            startup_id=startup.id,
            primary_bucket=classification.primary_bucket,
            secondary_buckets=classification.secondary_buckets or None,
            confidence=Decimal(str(classification.confidence)),
            model=STUB_MODEL,
            cost_usd=Decimal("0"),  # actual cost recorded in cost_ledger
            raw_response={"text": raw_text} if raw_text else None,
        )
    )

    # Low-confidence or OTHER → admin review queue (UND-107).
    if classification.confidence < 0.5 or classification.primary_bucket == "OTHER":
        session.add(
            AdminReviewQueue(
                target_type="bucket_classification",
                target_id=startup.id,
                state="PENDING",
                notes=(
                    f"Auto-queued: bucket={classification.primary_bucket}, "
                    f"confidence={classification.confidence:.2f}"
                ),
            )
        )

    await session.flush()
    return classification
