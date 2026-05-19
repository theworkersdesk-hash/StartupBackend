"""V5 initial schema

Revision ID: 0001
Revises:
Create Date: 2026-05-02 00:00:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import text
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    conn = op.get_bind()

    # Extensions
    conn.execute(text("CREATE EXTENSION IF NOT EXISTS pgcrypto"))
    conn.execute(text('CREATE EXTENSION IF NOT EXISTS "uuid-ossp"'))

    # Enums are auto-created by the first column-level sa.Enum reference below.

    # users
    op.create_table(
        "users",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=text("uuid_generate_v4()")),
        sa.Column("role", sa.Enum("FOUNDER", "INVESTOR", "ADMIN", name="user_role"), nullable=False),
        sa.Column("state", sa.Enum("PENDING_EMAIL", "PENDING_WHATSAPP", "PENDING_KYC", "PENDING_ADMIN_APPROVAL", "ACTIVE", "SUSPENDED", "DELETED", name="user_state"), nullable=False, server_default="PENDING_EMAIL"),
        sa.Column("full_name_encrypted", sa.LargeBinary, nullable=True),
        sa.Column("email_encrypted", sa.LargeBinary, nullable=False),
        sa.Column("email_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("whatsapp_number_encrypted", sa.LargeBinary, nullable=True),
        sa.Column("whatsapp_hash", sa.String(64), nullable=True),
        sa.Column("auth_provider", sa.String(32), nullable=False, server_default="email"),
        sa.Column("auth_provider_id", sa.String(255), nullable=True),
        sa.Column("password_hash", sa.String(255), nullable=True),
        sa.Column("email_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("whatsapp_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_users_email_hash", "users", ["email_hash"])
    op.create_index("ix_users_whatsapp_hash", "users", ["whatsapp_hash"])
    op.create_index("ix_users_auth_provider_id", "users", ["auth_provider_id"])

    # founder_identity
    op.create_table(
        "founder_identity",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=text("uuid_generate_v4()")),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True),
        sa.Column("id_type", sa.Enum("DPIIT", "CIN", "GSTIN", "UDYAM", "DIGILOCKER_PAN", name="id_type"), nullable=False),
        sa.Column("id_value_encrypted", sa.LargeBinary, nullable=False),
        sa.Column("authorized_signatory_pan_encrypted", sa.LargeBinary, nullable=True),
        sa.Column("rate_limit_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("verification_method", sa.String(32), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verification_payload", postgresql.JSONB, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_founder_identity_rate_limit_hash", "founder_identity", ["rate_limit_hash"])

    # investor_profile
    op.create_table(
        "investor_profile",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("display_name", sa.String(120), nullable=False),
        sa.Column("firm_name", sa.String(160), nullable=True),
        sa.Column("firm_url", sa.String(255), nullable=True),
        sa.Column("linkedin_url", sa.String(255), nullable=False),
        sa.Column("bio", sa.Text, nullable=True),
        sa.Column("approved_by_admin_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("total_interests_sent", sa.Integer, nullable=False, server_default="0"),
        sa.Column("total_responses_received", sa.Integer, nullable=False, server_default="0"),
        sa.Column("response_rate_30d", sa.Numeric(5, 4), nullable=True),
        sa.Column("response_rate_lifetime", sa.Numeric(5, 4), nullable=True),
        sa.Column("spam_flags_received", sa.Integer, nullable=False, server_default="0"),
        sa.Column("recent_investments", postgresql.JSONB, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    # startups
    op.create_table(
        "startups",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=text("uuid_generate_v4()")),
        sa.Column("founder_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("identity_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("founder_identity.id"), nullable=True),
        sa.Column("slug", sa.String(120), nullable=False, unique=True),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("tagline", sa.String(220), nullable=True),
        sa.Column("description", sa.Text, nullable=True),
        sa.Column("problem", sa.Text, nullable=True),
        sa.Column("solution", sa.Text, nullable=True),
        sa.Column("stage", sa.Enum("IDEA", "MVP", "EARLY_REVENUE", "GROWTH", name="startup_stage"), nullable=True),
        sa.Column("website", sa.String(255), nullable=True),
        sa.Column("founding_date", sa.Date, nullable=True),
        sa.Column("primary_bucket", sa.String(48), nullable=True),
        sa.Column("secondary_buckets", postgresql.ARRAY(sa.String(48)), nullable=True),
        sa.Column("bucket_confidence", sa.Numeric(3, 2), nullable=True),
        sa.Column("bucket_overridden_by_user", sa.Boolean, nullable=False, server_default="false"),
        sa.Column("state", sa.Enum("DRAFT", "PROFILE_COMPLETE", "SUBMISSION_QUEUED", "SCORING", "AWAITING_PUBLISH", "PUBLISHED", "HIDDEN", "REJECTED", name="startup_state"), nullable=False, server_default="DRAFT"),
        sa.Column("published_tier", sa.Enum("EMERGING", "NOTABLE", "BREAKTHROUGH", "FRONTIER", name="tier"), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("current_submission_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("revenue_range", sa.String(40), nullable=True),
        sa.Column("milestones", postgresql.JSONB, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_startups_state_published", "startups", ["state", "published_at"])
    op.create_index("ix_startups_primary_bucket", "startups", ["primary_bucket"])
    op.create_index("ix_startups_slug", "startups", ["slug"])

    # submissions
    op.create_table(
        "submissions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=text("uuid_generate_v4()")),
        sa.Column("startup_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("startups.id"), nullable=False),
        sa.Column("founder_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("identity_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("founder_identity.id"), nullable=False),
        sa.Column("state", sa.String(32), nullable=False, server_default="QUEUED"),
        sa.Column("video_r2_key", sa.String(255), nullable=True),
        sa.Column("doc_r2_key", sa.String(255), nullable=True),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("scored_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
    )

    # submission_ledger (append-only)
    op.create_table(
        "submission_ledger",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=text("uuid_generate_v4()")),
        sa.Column("submission_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("submissions.id"), nullable=False),
        sa.Column("from_state", sa.String(32), nullable=True),
        sa.Column("to_state", sa.String(32), nullable=False),
        sa.Column("actor", sa.String(32), nullable=False),
        sa.Column("reason", sa.Text, nullable=True),
        sa.Column("metadata", postgresql.JSONB, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_submission_ledger_submission_id", "submission_ledger", ["submission_id"])

    # connection_requests
    op.create_table(
        "connection_requests",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=text("uuid_generate_v4()")),
        sa.Column("investor_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("startup_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("startups.id"), nullable=False),
        sa.Column("founder_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("state", sa.Enum("EMAIL_SENT", "EMAIL_FAILED", "RESPONDED", "NO_RESPONSE", "FLAGGED_SPAM", "BLOCKED", name="connection_state"), nullable=False, server_default="EMAIL_SENT"),
        sa.Column("message", sa.Text, nullable=False),
        sa.Column("email_dispatched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("email_delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("email_provider_id", sa.String(255), nullable=True),
        sa.Column("responded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cooldown_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("char_length(message) BETWEEN 50 AND 500", name="ck_message_length"),
    )
    op.create_index("ix_conn_investor_created", "connection_requests", ["investor_id", "created_at"])
    op.create_index("ix_conn_startup_state", "connection_requests", ["startup_id", "state"])

    # cost_ledger (append-only)
    op.create_table(
        "cost_ledger",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=text("uuid_generate_v4()")),
        sa.Column("submission_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("classification_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("stage", sa.String(48), nullable=False),
        sa.Column("model", sa.String(64), nullable=False),
        sa.Column("tokens_in", sa.Integer, nullable=False, server_default="0"),
        sa.Column("tokens_out", sa.Integer, nullable=False, server_default="0"),
        sa.Column("cost_usd", sa.Numeric(10, 6), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_cost_ledger_submission_id", "cost_ledger", ["submission_id"])
    op.create_index("ix_cost_ledger_classification_id", "cost_ledger", ["classification_id"])

    # retention_policy
    op.create_table(
        "retention_policy",
        sa.Column("submission_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("submissions.id"), primary_key=True),
        sa.Column("video_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("legal_hold_flag", sa.Boolean, nullable=False, server_default="false"),
        sa.Column("deletion_triggered_at", sa.DateTime(timezone=True), nullable=True),
    )

    # user_email_state
    op.create_table(
        "user_email_state",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("email_hash", sa.String(64), nullable=False),
        sa.Column("mx_valid", sa.Boolean, nullable=False, server_default="false"),
        sa.Column("deliverability_score", sa.String(16), nullable=True),
        sa.Column("last_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_reverification_due", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_stale", sa.Boolean, nullable=False, server_default="false"),
    )

    # admin_review_queue
    op.create_table(
        "admin_review_queue",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=text("uuid_generate_v4()")),
        sa.Column("target_type", sa.String(32), nullable=False),
        sa.Column("target_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("state", sa.String(32), nullable=False, server_default="PENDING"),
        sa.Column("reviewer_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notes", sa.Text, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_admin_review_queue_target_id", "admin_review_queue", ["target_id"])

    # bucket_classification_log (append-only)
    op.create_table(
        "bucket_classification_log",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=text("uuid_generate_v4()")),
        sa.Column("startup_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("startups.id"), nullable=False),
        sa.Column("primary_bucket", sa.String(48), nullable=False),
        sa.Column("secondary_buckets", postgresql.ARRAY(sa.String(48)), nullable=True),
        sa.Column("confidence", sa.Numeric(3, 2), nullable=False),
        sa.Column("model", sa.String(64), nullable=False),
        sa.Column("cost_usd", sa.Numeric(10, 6), nullable=False),
        sa.Column("raw_response", postgresql.JSONB, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_bucket_classification_log_startup_id", "bucket_classification_log", ["startup_id"])


def downgrade() -> None:
    op.drop_table("bucket_classification_log")
    op.drop_table("admin_review_queue")
    op.drop_table("user_email_state")
    op.drop_table("retention_policy")
    op.drop_table("cost_ledger")
    op.drop_table("connection_requests")
    op.drop_table("submission_ledger")
    op.drop_table("submissions")
    op.drop_table("startups")
    op.drop_table("investor_profile")
    op.drop_table("founder_identity")
    op.drop_table("users")

    conn = op.get_bind()
    for enum_name in [
        "connection_state", "tier", "startup_state", "startup_stage",
        "id_type", "user_state", "user_role",
    ]:
        conn.execute(text(f"DROP TYPE IF EXISTS {enum_name}"))
