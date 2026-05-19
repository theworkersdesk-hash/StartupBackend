"""V5: CHECK constraint on startups.primary_bucket + secondary_buckets length

Revision ID: 0002
Revises: 0001
Create Date: 2026-05-11 00:00:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "0002"
down_revision: Union[str, None] = "0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


BUCKETS = (
    "FINTECH", "HEALTHTECH", "EDTECH", "AI_ML_DATA", "DEVTOOLS_INFRA",
    "SAAS_ENTERPRISE", "SAAS_SMB", "CONSUMER_INTERNET", "ECOMMERCE_D2C",
    "CLIMATE_SUSTAINABILITY", "MOBILITY_TRANSPORT", "LOGISTICS_SUPPLY_CHAIN",
    "PROPTECH_REALESTATE", "AGRITECH", "FOODTECH", "GAMING_ENTERTAINMENT",
    "WEB3_CRYPTO", "HARDWARE_IOT", "BIOTECH_DEEPSCIENCE", "MEDIA_CONTENT",
    "CYBERSECURITY", "HR_WORKTECH", "LEGALTECH", "OTHER",
)


def upgrade() -> None:
    conn = op.get_bind()
    quoted = ", ".join(f"'{b}'" for b in BUCKETS)
    conn.execute(
        text(
            f"ALTER TABLE startups ADD CONSTRAINT ck_startups_primary_bucket "
            f"CHECK (primary_bucket IS NULL OR primary_bucket IN ({quoted}))"
        )
    )
    # secondary_buckets max length of 2 (varchar[])
    conn.execute(
        text(
            "ALTER TABLE startups ADD CONSTRAINT ck_startups_secondary_buckets_len "
            "CHECK (secondary_buckets IS NULL OR cardinality(secondary_buckets) <= 2)"
        )
    )


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(text("ALTER TABLE startups DROP CONSTRAINT IF EXISTS ck_startups_secondary_buckets_len"))
    conn.execute(text("ALTER TABLE startups DROP CONSTRAINT IF EXISTS ck_startups_primary_bucket"))
