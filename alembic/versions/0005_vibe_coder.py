"""Vibe Coder schema: VIBE_CODER role, profile, projects (≤3, name immutable,
no delete), append-only ledger, peer ratings (1–5 stars, ≤3 targets per rater).

Revision ID: 0005
Revises: 0004
Create Date: 2026-05-19 00:00:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import text
from sqlalchemy.dialects import postgresql


revision: str = "0005"
down_revision: Union[str, None] = "0004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    conn = op.get_bind()

    # 1) Extend user_role enum with VIBE_CODER (must be a top-level statement;
    #    ALTER TYPE ADD VALUE cannot run inside a transaction in older PG, but
    #    Alembic's online mode handles this on PG 12+).
    conn.execute(text("ALTER TYPE user_role ADD VALUE IF NOT EXISTS 'VIBE_CODER'"))

    # 2) Vibe-coder verdict tier — 5 levels, distinct from startup `tier` enum.
    conn.execute(
        text(
            """
            DO $$
            BEGIN
                IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'vibe_tier') THEN
                    CREATE TYPE vibe_tier AS ENUM (
                        'DRAFT', 'BUILT', 'POLISHED', 'PROVEN', 'LANDMARK'
                    );
                END IF;
            END$$;
            """
        )
    )

    # 3) Project lifecycle. Mirrors startup_state but for projects.
    conn.execute(
        text(
            """
            DO $$
            BEGIN
                IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'vibe_project_state') THEN
                    CREATE TYPE vibe_project_state AS ENUM (
                        'DRAFT', 'QUEUED', 'VALIDATING', 'PROCESSING', 'SCORING',
                        'AWAITING_PUBLISH', 'PUBLISHED', 'HIDDEN',
                        'FAILED', 'TIMEOUT', 'REJECTED'
                    );
                END IF;
            END$$;
            """
        )
    )

    # 4) vibe_coder_profile
    op.create_table(
        "vibe_coder_profile",
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("display_name", sa.String(120), nullable=False),
        sa.Column("github_handle", sa.String(60), nullable=True),
        sa.Column("github_user_id", sa.String(64), nullable=True),
        sa.Column("github_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("github_oauth_token_enc", sa.LargeBinary, nullable=True),
        # PAN: deterministic hash for lookup/uniqueness; encrypted bytea for storage.
        sa.Column("pan_hash", sa.String(64), nullable=True),
        sa.Column("pan_encrypted", sa.LargeBinary, nullable=True),
        sa.Column("pan_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("pan_verification_method", sa.String(32), nullable=True),
        sa.Column("bio", sa.Text, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("github_user_id", name="uq_vibe_coder_github_user_id"),
        sa.UniqueConstraint("pan_hash", name="uq_vibe_coder_pan_hash"),
    )
    op.create_index("ix_vibe_coder_github_handle", "vibe_coder_profile", ["github_handle"])

    # 5) vibe_projects — max 3 per vibe coder, name immutable post-insert.
    #    The 3-cap is enforced at the service layer + a partial unique index on
    #    sequence_no in [1,2,3] (sequence_no is the slot number 1/2/3).
    op.create_table(
        "vibe_projects",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=text("uuid_generate_v4()"),
        ),
        sa.Column(
            "vibe_coder_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id"),
            nullable=False,
        ),
        sa.Column("sequence_no", sa.SmallInteger, nullable=False),
        sa.Column("slug", sa.String(140), nullable=False, unique=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("description", sa.Text, nullable=True),
        sa.Column("github_repo_url", sa.String(255), nullable=True),
        sa.Column("live_url", sa.String(255), nullable=True),
        sa.Column("tech_stack", postgresql.ARRAY(sa.String(40)), nullable=True),
        sa.Column("video_r2_key", sa.String(255), nullable=True),
        sa.Column(
            "state",
            postgresql.ENUM(
                "DRAFT",
                "QUEUED",
                "VALIDATING",
                "PROCESSING",
                "SCORING",
                "AWAITING_PUBLISH",
                "PUBLISHED",
                "HIDDEN",
                "FAILED",
                "TIMEOUT",
                "REJECTED",
                name="vibe_project_state",
                create_type=False,
            ),
            nullable=False,
            server_default="DRAFT",
        ),
        sa.Column(
            "published_tier",
            postgresql.ENUM(
                "DRAFT",
                "BUILT",
                "POLISHED",
                "PROVEN",
                "LANDMARK",
                name="vibe_tier",
                create_type=False,
            ),
            nullable=True,
        ),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("scored_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("sequence_no BETWEEN 1 AND 3", name="ck_vibe_projects_seq_range"),
        sa.UniqueConstraint("vibe_coder_id", "sequence_no", name="uq_vibe_projects_coder_seq"),
    )
    op.create_index("ix_vibe_projects_vibe_coder_id", "vibe_projects", ["vibe_coder_id"])
    op.create_index("ix_vibe_projects_state_published", "vibe_projects", ["state", "published_at"])
    op.create_index("ix_vibe_projects_slug", "vibe_projects", ["slug"])

    # Trigger: prevent UPDATE of `name` after row is inserted.
    conn.execute(
        text(
            """
            CREATE OR REPLACE FUNCTION vibe_projects_block_name_update()
            RETURNS trigger AS $$
            BEGIN
                IF NEW.name IS DISTINCT FROM OLD.name THEN
                    RAISE EXCEPTION 'vibe_projects.name is immutable';
                END IF;
                RETURN NEW;
            END;
            $$ LANGUAGE plpgsql;
            """
        )
    )
    conn.execute(
        text(
            """
            CREATE TRIGGER trg_vibe_projects_block_name_update
            BEFORE UPDATE ON vibe_projects
            FOR EACH ROW EXECUTE FUNCTION vibe_projects_block_name_update();
            """
        )
    )

    # Trigger: block DELETE entirely (Hardening parity with submission_ledger
    # spirit — once a project is added, it stays in the record).
    conn.execute(
        text(
            """
            CREATE OR REPLACE FUNCTION vibe_projects_block_delete()
            RETURNS trigger AS $$
            BEGIN
                RAISE EXCEPTION 'vibe_projects rows cannot be deleted; use state=HIDDEN';
            END;
            $$ LANGUAGE plpgsql;
            """
        )
    )
    conn.execute(
        text(
            """
            CREATE TRIGGER trg_vibe_projects_block_delete
            BEFORE DELETE ON vibe_projects
            FOR EACH ROW EXECUTE FUNCTION vibe_projects_block_delete();
            """
        )
    )

    # 6) vibe_project_ledger — APPEND-ONLY state-transition audit.
    op.create_table(
        "vibe_project_ledger",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=text("uuid_generate_v4()"),
        ),
        sa.Column(
            "project_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("vibe_projects.id"),
            nullable=False,
        ),
        sa.Column("from_state", sa.String(32), nullable=True),
        sa.Column("to_state", sa.String(32), nullable=False),
        sa.Column("actor", sa.String(32), nullable=False),
        sa.Column("reason", sa.Text, nullable=True),
        sa.Column("metadata", postgresql.JSONB, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_vibe_project_ledger_project_id", "vibe_project_ledger", ["project_id"])

    # 7) vibe_project_peer_ratings — 1-5 stars, one rating per (rater, project),
    #    ≤3 distinct projects rated per rater (enforced at service layer +
    #    convenience read via aggregate query).
    op.create_table(
        "vibe_project_peer_ratings",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=text("uuid_generate_v4()"),
        ),
        sa.Column(
            "rater_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id"),
            nullable=False,
        ),
        sa.Column(
            "project_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("vibe_projects.id"),
            nullable=False,
        ),
        sa.Column("stars", sa.SmallInteger, nullable=False),
        sa.Column("note", sa.Text, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("stars BETWEEN 1 AND 5", name="ck_vibe_peer_stars_range"),
        sa.UniqueConstraint("rater_id", "project_id", name="uq_vibe_peer_rater_project"),
    )
    op.create_index("ix_vibe_peer_project_id", "vibe_project_peer_ratings", ["project_id"])
    op.create_index("ix_vibe_peer_rater_id", "vibe_project_peer_ratings", ["rater_id"])


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(text("DROP TRIGGER IF EXISTS trg_vibe_projects_block_delete ON vibe_projects"))
    conn.execute(text("DROP TRIGGER IF EXISTS trg_vibe_projects_block_name_update ON vibe_projects"))
    conn.execute(text("DROP FUNCTION IF EXISTS vibe_projects_block_delete()"))
    conn.execute(text("DROP FUNCTION IF EXISTS vibe_projects_block_name_update()"))

    op.drop_table("vibe_project_peer_ratings")
    op.drop_table("vibe_project_ledger")
    op.drop_table("vibe_projects")
    op.drop_table("vibe_coder_profile")

    conn.execute(text("DROP TYPE IF EXISTS vibe_project_state"))
    conn.execute(text("DROP TYPE IF EXISTS vibe_tier"))
    # NOTE: user_role enum keeps the VIBE_CODER value — Postgres has no clean
    # way to remove an enum value. Acceptable; downgrade is dev-only.
