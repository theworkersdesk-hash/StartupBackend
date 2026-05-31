"""Canonical V5 bucket list (PLAN_V5 §2). Stable string enum values.

Adding a new bucket is a two-step deploy:
1. Append the value here + ship a new alembic migration extending the
   `startup_bucket` enum / CHECK constraint.
2. Once the migration is live, surface the new bucket in the UI dropdown.
"""
from __future__ import annotations

from typing import Final

BUCKETS: Final[tuple[str, ...]] = (
    "FINTECH",
    "HEALTHTECH",
    "EDTECH",
    "AI_ML_DATA",
    "DEVTOOLS_INFRA",
    "SAAS_ENTERPRISE",
    "SAAS_SMB",
    "CONSUMER_INTERNET",
    "ECOMMERCE_D2C",
    "CLIMATE_SUSTAINABILITY",
    "MOBILITY_TRANSPORT",
    "LOGISTICS_SUPPLY_CHAIN",
    "PROPTECH_REALESTATE",
    "AGRITECH",
    "FOODTECH",
    "GAMING_ENTERTAINMENT",
    "WEB3_CRYPTO",
    "HARDWARE_IOT",
    "BIOTECH_DEEPSCIENCE",
    "MEDIA_CONTENT",
    "CYBERSECURITY",
    "HR_WORKTECH",
    "LEGALTECH",
    "OTHER",
)

BUCKET_SET: Final[frozenset[str]] = frozenset(BUCKETS)


def is_valid_bucket(b: str) -> bool:
    return b in BUCKET_SET


def normalize_bucket(b: str) -> str:
    """Canonicalise a bucket label, coercing anything unrecognised to the
    explicit ``OTHER`` catch-all.

    Callers include LLM classifier output and founder/admin overrides — none
    should raise (which previously surfaced as an unhandled 500 on the override
    paths). Use ``is_valid_bucket`` where strict validation is required.
    """
    n = (b or "").strip().upper().replace("-", "_").replace(" ", "_")
    return n if n in BUCKET_SET else "OTHER"


# Human-readable labels for the UI dropdown.
BUCKET_LABELS: Final[dict[str, str]] = {
    "FINTECH": "Fintech",
    "HEALTHTECH": "Healthtech",
    "EDTECH": "Edtech",
    "AI_ML_DATA": "AI / ML / Data",
    "DEVTOOLS_INFRA": "Dev Tools & Infra",
    "SAAS_ENTERPRISE": "SaaS — Enterprise",
    "SAAS_SMB": "SaaS — SMB",
    "CONSUMER_INTERNET": "Consumer Internet",
    "ECOMMERCE_D2C": "E-commerce / D2C",
    "CLIMATE_SUSTAINABILITY": "Climate & Sustainability",
    "MOBILITY_TRANSPORT": "Mobility & Transport",
    "LOGISTICS_SUPPLY_CHAIN": "Logistics & Supply Chain",
    "PROPTECH_REALESTATE": "Proptech & Real Estate",
    "AGRITECH": "Agritech",
    "FOODTECH": "Foodtech",
    "GAMING_ENTERTAINMENT": "Gaming & Entertainment",
    "WEB3_CRYPTO": "Web3 / Crypto",
    "HARDWARE_IOT": "Hardware & IoT",
    "BIOTECH_DEEPSCIENCE": "Biotech & Deep Science",
    "MEDIA_CONTENT": "Media & Content",
    "CYBERSECURITY": "Cybersecurity",
    "HR_WORKTECH": "HR & Worktech",
    "LEGALTECH": "Legaltech",
    "OTHER": "Other",
}
