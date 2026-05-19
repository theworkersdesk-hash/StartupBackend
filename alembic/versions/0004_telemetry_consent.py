"""Telemetry events + DPDP consent records (UND-053, UND-054).

- `telemetry_events` is an append-only log of significant business events
  (submission_created, interest_dispatched, bucket_classified, ...). It is
  *separate* from the immutable `submission_ledger` / `cost_ledger` rails;
  those remain the audit source of truth.
- `consent_records` captures every explicit consent flip (signup ToS, video
  retention, marketing emails). Required by DPDP for "explicit consent at
  submission" + purpose limitation.

Revision ID: 0004
Revises: 0003
Create Date: 2026-05-11 00:00:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "0004"
down_revision: Union[str, None] = "0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    conn = op.get_bind()
    conn.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS telemetry_events (
                id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                event_name      VARCHAR(64) NOT NULL,
                actor_type      VARCHAR(16) NOT NULL,
                actor_id        UUID NULL,
                subject_type    VARCHAR(32) NULL,
                subject_id      UUID NULL,
                properties      JSONB NOT NULL DEFAULT '{}'::jsonb,
                created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_telemetry_event_created "
            "ON telemetry_events (event_name, created_at DESC)"
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_telemetry_actor "
            "ON telemetry_events (actor_id, created_at DESC)"
        )
    )

    conn.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS consent_records (
                id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                user_id         UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                purpose         VARCHAR(64) NOT NULL,
                granted         BOOLEAN NOT NULL,
                version         VARCHAR(32) NOT NULL,
                ip_addr         VARCHAR(64) NULL,
                user_agent      TEXT NULL,
                created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_consent_user_purpose "
            "ON consent_records (user_id, purpose, created_at DESC)"
        )
    )


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(text("DROP TABLE IF EXISTS consent_records"))
    conn.execute(text("DROP TABLE IF EXISTS telemetry_events"))
