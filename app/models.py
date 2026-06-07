"""V5 SQLAlchemy models. Unified users table + per-role profile tables.

PII columns are BYTEA and are written/read via pgcrypto raw SQL; never bind
plaintext PII via the ORM. Lookup is via deterministic *_hash columns.

Append-only tables (submission_ledger, cost_ledger, bucket_classification_log)
must be inserted only — never UPDATE or DELETE rows.
"""
from __future__ import annotations

import enum
import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    JSON,
    LargeBinary,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import DeclarativeBase, relationship
from sqlalchemy.types import TypeDecorator


class StringArray(TypeDecorator):
    """A list-of-strings column.

    Emits Postgres ``ARRAY(String(n))`` in production (DDL unchanged — no
    migration needed) and falls back to a JSON list on other dialects (the
    SQLite test database), so the same models compile everywhere.
    """

    impl = JSON
    cache_ok = True

    def __init__(self, length: int | None = None) -> None:
        self._length = length
        super().__init__()

    def load_dialect_impl(self, dialect):  # noqa: ANN001 - SQLAlchemy hook
        if dialect.name == "postgresql":
            return dialect.type_descriptor(ARRAY(String(self._length)))
        return dialect.type_descriptor(JSON())


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


# ---- Enums --------------------------------------------------------------

class UserRole(str, enum.Enum):
    FOUNDER = "FOUNDER"
    INVESTOR = "INVESTOR"
    ADMIN = "ADMIN"
    VIBE_CODER = "VIBE_CODER"


class UserState(str, enum.Enum):
    PENDING_EMAIL = "PENDING_EMAIL"
    PENDING_WHATSAPP = "PENDING_WHATSAPP"
    PENDING_KYC = "PENDING_KYC"
    PENDING_ADMIN_APPROVAL = "PENDING_ADMIN_APPROVAL"
    ACTIVE = "ACTIVE"
    SUSPENDED = "SUSPENDED"
    DELETED = "DELETED"


class IdType(str, enum.Enum):
    DPIIT = "DPIIT"
    CIN = "CIN"
    GSTIN = "GSTIN"
    UDYAM = "UDYAM"
    DIGILOCKER_PAN = "DIGILOCKER_PAN"


class StartupStage(str, enum.Enum):
    IDEA = "IDEA"
    MVP = "MVP"
    EARLY_REVENUE = "EARLY_REVENUE"
    GROWTH = "GROWTH"


class StartupState(str, enum.Enum):
    DRAFT = "DRAFT"
    PROFILE_COMPLETE = "PROFILE_COMPLETE"
    SUBMISSION_QUEUED = "SUBMISSION_QUEUED"
    SCORING = "SCORING"
    AWAITING_PUBLISH = "AWAITING_PUBLISH"
    PUBLISHED = "PUBLISHED"
    HIDDEN = "HIDDEN"
    REJECTED = "REJECTED"


class Tier(str, enum.Enum):
    EMERGING = "EMERGING"
    NOTABLE = "NOTABLE"
    BREAKTHROUGH = "BREAKTHROUGH"
    FRONTIER = "FRONTIER"


class ConnectionState(str, enum.Enum):
    EMAIL_SENT = "EMAIL_SENT"
    EMAIL_FAILED = "EMAIL_FAILED"
    RESPONDED = "RESPONDED"
    NO_RESPONSE = "NO_RESPONSE"
    FLAGGED_SPAM = "FLAGGED_SPAM"
    BLOCKED = "BLOCKED"


class VibeTier(str, enum.Enum):
    """Vibe-coder verdict ladder — deliberately distinct from startup `Tier`."""
    DRAFT = "DRAFT"
    BUILT = "BUILT"
    POLISHED = "POLISHED"
    PROVEN = "PROVEN"
    LANDMARK = "LANDMARK"


class VibeProjectState(str, enum.Enum):
    DRAFT = "DRAFT"
    QUEUED = "QUEUED"
    VALIDATING = "VALIDATING"
    PROCESSING = "PROCESSING"
    SCORING = "SCORING"
    AWAITING_PUBLISH = "AWAITING_PUBLISH"
    PUBLISHED = "PUBLISHED"
    HIDDEN = "HIDDEN"
    FAILED = "FAILED"
    TIMEOUT = "TIMEOUT"
    REJECTED = "REJECTED"


# ---- users --------------------------------------------------------------

class User(Base):
    __tablename__ = "users"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    role = Column(Enum(UserRole, name="user_role"), nullable=False)
    state = Column(
        Enum(UserState, name="user_state"),
        nullable=False,
        default=UserState.PENDING_EMAIL,
    )

    # Public-ish handle. Stored case-preserving; uniqueness is enforced
    # case-insensitively at the DB layer (functional unique index on LOWER()).
    # Optional in the model so legacy rows survive the migration; the signup
    # Pydantic schemas require it for every new account.
    username = Column(String(40), nullable=True, unique=True)

    # PII — written via pgcrypto in raw SQL, never bound here as plaintext.
    full_name_encrypted = Column(LargeBinary, nullable=True)
    email_encrypted = Column(LargeBinary, nullable=False)
    email_hash = Column(String(64), nullable=False, unique=True, index=True)
    whatsapp_number_encrypted = Column(LargeBinary, nullable=True)
    whatsapp_hash = Column(String(64), nullable=True, index=True)

    auth_provider = Column(String(32), nullable=False, default="email")
    auth_provider_id = Column(String(255), nullable=True, index=True)
    password_hash = Column(String(255), nullable=True)

    email_verified_at = Column(DateTime(timezone=True), nullable=True)
    whatsapp_verified_at = Column(DateTime(timezone=True), nullable=True)
    last_login_at = Column(DateTime(timezone=True), nullable=True)
    deleted_at = Column(DateTime(timezone=True), nullable=True)

    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
    )

    # relationships
    founder_identity = relationship("FounderIdentity", back_populates="user", uselist=False)
    investor_profile = relationship(
        "InvestorProfile", back_populates="user", uselist=False, foreign_keys="InvestorProfile.user_id"
    )
    startups = relationship("Startup", back_populates="founder", foreign_keys="Startup.founder_id")
    email_state = relationship("UserEmailState", back_populates="user", uselist=False)


# ---- founder_identity ---------------------------------------------------

class FounderIdentity(Base):
    __tablename__ = "founder_identity"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id = Column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True)

    id_type = Column(Enum(IdType, name="id_type"), nullable=False)
    id_value_encrypted = Column(LargeBinary, nullable=False)
    authorized_signatory_pan_encrypted = Column(LargeBinary, nullable=True)

    # sha256(id_type + id_value + pan). UNIQUE. Cannot be bypassed by switching id_type.
    rate_limit_hash = Column(String(64), nullable=False, unique=True, index=True)

    verification_method = Column(String(32), nullable=True)
    verified_at = Column(DateTime(timezone=True), nullable=True)
    verification_payload = Column(JSON, nullable=True)

    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now())

    user = relationship("User", back_populates="founder_identity")


# ---- investor_profile ---------------------------------------------------

class InvestorProfile(Base):
    __tablename__ = "investor_profile"

    user_id = Column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)

    display_name = Column(String(120), nullable=False)
    firm_name = Column(String(160), nullable=True)
    firm_url = Column(String(255), nullable=True)
    linkedin_url = Column(String(255), nullable=False)
    bio = Column(Text, nullable=True)

    approved_by_admin_id = Column(Uuid, ForeignKey("users.id"), nullable=True)
    approved_at = Column(DateTime(timezone=True), nullable=True)

    total_interests_sent = Column(Integer, nullable=False, default=0)
    total_responses_received = Column(Integer, nullable=False, default=0)
    response_rate_30d = Column(Numeric(5, 4), nullable=True)
    response_rate_lifetime = Column(Numeric(5, 4), nullable=True)
    spam_flags_received = Column(Integer, nullable=False, default=0)
    recent_investments = Column(JSON, nullable=True)

    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
    )

    user = relationship("User", back_populates="investor_profile", foreign_keys=[user_id])


# ---- startups -----------------------------------------------------------

class Startup(Base):
    __tablename__ = "startups"
    __table_args__ = (
        Index("ix_startups_state_published", "state", "published_at"),
        Index("ix_startups_primary_bucket", "primary_bucket"),
    )

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    founder_id = Column(Uuid, ForeignKey("users.id"), nullable=False)
    identity_id = Column(Uuid, ForeignKey("founder_identity.id"), nullable=True)

    slug = Column(String(120), nullable=False, unique=True, index=True)
    name = Column(String(160), nullable=False)
    tagline = Column(String(220), nullable=True)
    description = Column(Text, nullable=True)
    problem = Column(Text, nullable=True)
    solution = Column(Text, nullable=True)

    stage = Column(Enum(StartupStage, name="startup_stage"), nullable=True)
    website = Column(String(255), nullable=True)
    founding_date = Column(Date, nullable=True)

    primary_bucket = Column(String(48), nullable=True)
    secondary_buckets = Column(StringArray(48), nullable=True)
    bucket_confidence = Column(Numeric(3, 2), nullable=True)
    bucket_overridden_by_user = Column(Boolean, nullable=False, default=False)

    state = Column(Enum(StartupState, name="startup_state"), nullable=False, default=StartupState.DRAFT)
    published_tier = Column(Enum(Tier, name="tier"), nullable=True)
    published_at = Column(DateTime(timezone=True), nullable=True)
    current_submission_id = Column(Uuid, nullable=True)

    revenue_range = Column(String(40), nullable=True)
    milestones = Column(JSON, nullable=True)

    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
    )

    founder = relationship("User", back_populates="startups", foreign_keys=[founder_id])


# ---- submissions --------------------------------------------------------

class Submission(Base):
    __tablename__ = "submissions"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    startup_id = Column(Uuid, ForeignKey("startups.id"), nullable=False)
    founder_id = Column(Uuid, ForeignKey("users.id"), nullable=False)
    identity_id = Column(Uuid, ForeignKey("founder_identity.id"), nullable=False)

    state = Column(String(32), nullable=False, default="QUEUED")
    published_tier = Column(Enum(Tier, name="tier"), nullable=True)
    video_r2_key = Column(String(255), nullable=True)
    doc_r2_key = Column(String(255), nullable=True)

    # Pipeline runner bookkeeping (Hardening Rule 3 — full failure semantics).
    # `attempts` counts pipeline-driver passes; `next_attempt_at` gates the
    # exponential backoff (1/5/30 min); `processing_started_at` anchors the
    # 60-minute hard timeout; `last_error` is the most recent transient reason.
    attempts = Column(Integer, nullable=False, default=0)
    next_attempt_at = Column(DateTime(timezone=True), nullable=True)
    processing_started_at = Column(DateTime(timezone=True), nullable=True)
    last_error = Column(Text, nullable=True)
    paid = Column(Boolean, nullable=False, default=False)

    submitted_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now())
    scored_at = Column(DateTime(timezone=True), nullable=True)
    published_at = Column(DateTime(timezone=True), nullable=True)


# ---- submission_ledger (APPEND-ONLY) ------------------------------------

class SubmissionLedger(Base):
    __tablename__ = "submission_ledger"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    submission_id = Column(Uuid, ForeignKey("submissions.id"), nullable=False, index=True)
    from_state = Column(String(32), nullable=True)
    to_state = Column(String(32), nullable=False)
    actor = Column(String(32), nullable=False)
    reason = Column(Text, nullable=True)
    extra = Column("metadata", JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now())


# ---- payments (Founders Club ₹199 gate fee) -----------------------------

class Payment(Base):
    """One payment intent per submission (Razorpay order → webhook capture).

    The submission's `paid` flag is the authority the pipeline reads; this
    table is the provider-facing audit record. Status is provider-driven:
    CREATED → PAID | FAILED. Never delete rows.
    """
    __tablename__ = "payments"
    __table_args__ = (
        Index("ix_payments_submission", "submission_id"),
        Index("ix_payments_order", "provider_order_id"),
    )

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    submission_id = Column(Uuid, ForeignKey("submissions.id"), nullable=False)
    founder_id = Column(Uuid, ForeignKey("users.id"), nullable=False)

    amount_inr = Column(Integer, nullable=False)
    currency = Column(String(3), nullable=False, default="INR")
    provider = Column(String(16), nullable=False, default="razorpay")
    provider_order_id = Column(String(64), nullable=True)
    provider_payment_id = Column(String(64), nullable=True)
    status = Column(String(16), nullable=False, default="CREATED")

    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
    )


# ---- connection_requests ------------------------------------------------

class ConnectionRequest(Base):
    __tablename__ = "connection_requests"
    __table_args__ = (
        Index("ix_conn_investor_created", "investor_id", "created_at"),
        Index("ix_conn_startup_state", "startup_id", "state"),
    )

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    investor_id = Column(Uuid, ForeignKey("users.id"), nullable=False)
    startup_id = Column(Uuid, ForeignKey("startups.id"), nullable=False)
    founder_id = Column(Uuid, ForeignKey("users.id"), nullable=False)

    state = Column(Enum(ConnectionState, name="connection_state"), nullable=False, default=ConnectionState.EMAIL_SENT)
    message = Column(Text, nullable=False)

    email_dispatched_at = Column(DateTime(timezone=True), nullable=True)
    email_delivered_at = Column(DateTime(timezone=True), nullable=True)
    email_provider_id = Column(String(255), nullable=True)

    responded_at = Column(DateTime(timezone=True), nullable=True)
    cooldown_until = Column(DateTime(timezone=True), nullable=True)

    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now())


# ---- cost_ledger (APPEND-ONLY) -----------------------------------------

class CostLedger(Base):
    __tablename__ = "cost_ledger"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    submission_id = Column(Uuid, nullable=True, index=True)
    classification_id = Column(Uuid, nullable=True, index=True)
    stage = Column(String(48), nullable=False)
    model = Column(String(64), nullable=False)
    tokens_in = Column(Integer, nullable=False, default=0)
    tokens_out = Column(Integer, nullable=False, default=0)
    cost_usd = Column(Numeric(10, 6), nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now())


# ---- retention_policy ---------------------------------------------------

class RetentionPolicy(Base):
    __tablename__ = "retention_policy"

    submission_id = Column(Uuid, ForeignKey("submissions.id"), primary_key=True)
    video_expires_at = Column(DateTime(timezone=True), nullable=False)
    legal_hold_flag = Column(Boolean, nullable=False, default=False)
    deletion_triggered_at = Column(DateTime(timezone=True), nullable=True)


# ---- user_email_state ---------------------------------------------------

class UserEmailState(Base):
    __tablename__ = "user_email_state"

    user_id = Column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    email_hash = Column(String(64), nullable=False)
    mx_valid = Column(Boolean, nullable=False, default=False)
    deliverability_score = Column(String(16), nullable=True)
    last_verified_at = Column(DateTime(timezone=True), nullable=True)
    next_reverification_due = Column(DateTime(timezone=True), nullable=True)
    is_stale = Column(Boolean, nullable=False, default=False)

    user = relationship("User", back_populates="email_state")


# ---- admin_review_queue -------------------------------------------------

class AdminReviewQueue(Base):
    __tablename__ = "admin_review_queue"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    target_type = Column(String(32), nullable=False)
    target_id = Column(Uuid, nullable=False, index=True)
    state = Column(String(32), nullable=False, default="PENDING")
    reviewer_id = Column(Uuid, ForeignKey("users.id"), nullable=True)
    reviewed_at = Column(DateTime(timezone=True), nullable=True)
    notes = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now())


# ---- bucket_classification_log (APPEND-ONLY) ----------------------------

class BucketClassificationLog(Base):
    __tablename__ = "bucket_classification_log"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    startup_id = Column(Uuid, ForeignKey("startups.id"), nullable=False, index=True)
    primary_bucket = Column(String(48), nullable=False)
    secondary_buckets = Column(StringArray(48), nullable=True)
    confidence = Column(Numeric(3, 2), nullable=False)
    model = Column(String(64), nullable=False)
    cost_usd = Column(Numeric(10, 6), nullable=False)
    raw_response = Column(JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now())


# ---- telemetry_events (APPEND-ONLY) ------------------------------------

class TelemetryEvent(Base):
    __tablename__ = "telemetry_events"
    __table_args__ = (
        Index("ix_telemetry_event_created", "event_name", "created_at"),
        Index("ix_telemetry_actor", "actor_id", "created_at"),
    )

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    event_name = Column(String(64), nullable=False)
    actor_type = Column(String(16), nullable=False)
    actor_id = Column(Uuid, nullable=True)
    subject_type = Column(String(32), nullable=True)
    subject_id = Column(Uuid, nullable=True)
    properties = Column(JSON, nullable=False, default=dict)
    created_at = Column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


# ---- vibe_coder_profile -------------------------------------------------

class VibeCoderProfile(Base):
    __tablename__ = "vibe_coder_profile"

    user_id = Column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)

    display_name = Column(String(120), nullable=False)
    github_handle = Column(String(60), nullable=True, index=True)
    github_user_id = Column(String(64), nullable=True, unique=True)
    github_verified_at = Column(DateTime(timezone=True), nullable=True)
    github_oauth_token_enc = Column(LargeBinary, nullable=True)

    pan_hash = Column(String(64), nullable=True, unique=True)
    pan_encrypted = Column(LargeBinary, nullable=True)
    pan_verified_at = Column(DateTime(timezone=True), nullable=True)
    pan_verification_method = Column(String(32), nullable=True)

    bio = Column(Text, nullable=True)

    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
    )


# ---- vibe_projects ------------------------------------------------------
#
# Hardening: name is immutable after insert (DB trigger), rows cannot be
# deleted (DB trigger — use state=HIDDEN instead), max 3 projects per coder
# enforced by `sequence_no BETWEEN 1 AND 3` + UNIQUE(vibe_coder_id, sequence_no).

class VibeProject(Base):
    __tablename__ = "vibe_projects"
    __table_args__ = (
        CheckConstraint("sequence_no BETWEEN 1 AND 3", name="ck_vibe_projects_seq_range"),
        UniqueConstraint("vibe_coder_id", "sequence_no", name="uq_vibe_projects_coder_seq"),
        Index("ix_vibe_projects_vibe_coder_id", "vibe_coder_id"),
        Index("ix_vibe_projects_state_published", "state", "published_at"),
    )

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    vibe_coder_id = Column(Uuid, ForeignKey("users.id"), nullable=False)
    sequence_no = Column(SmallInteger, nullable=False)

    slug = Column(String(140), nullable=False, unique=True, index=True)
    name = Column(String(120), nullable=False)  # immutable post-insert (DB trigger)
    description = Column(Text, nullable=True)   # only mutable user-facing field
    github_repo_url = Column(String(255), nullable=True)
    live_url = Column(String(255), nullable=True)
    tech_stack = Column(StringArray(40), nullable=True)
    video_r2_key = Column(String(255), nullable=True)

    state = Column(
        Enum(VibeProjectState, name="vibe_project_state"),
        nullable=False,
        default=VibeProjectState.DRAFT,
    )
    published_tier = Column(Enum(VibeTier, name="vibe_tier"), nullable=True)

    submitted_at = Column(DateTime(timezone=True), nullable=True)
    scored_at = Column(DateTime(timezone=True), nullable=True)
    published_at = Column(DateTime(timezone=True), nullable=True)

    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
    )


# ---- vibe_project_ledger (APPEND-ONLY) ----------------------------------

class VibeProjectLedger(Base):
    __tablename__ = "vibe_project_ledger"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    project_id = Column(Uuid, ForeignKey("vibe_projects.id"), nullable=False, index=True)
    from_state = Column(String(32), nullable=True)
    to_state = Column(String(32), nullable=False)
    actor = Column(String(32), nullable=False)
    reason = Column(Text, nullable=True)
    extra = Column("metadata", JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now())


# ---- vibe_project_peer_ratings ------------------------------------------
#
# Peer-to-peer 1-5 stars from other vibe coders. One rating per
# (rater, project). ≤3 distinct projects rated lifetime per rater —
# enforced at the service layer (see app/services/vibe_coder.py).

class VibeProjectPeerRating(Base):
    __tablename__ = "vibe_project_peer_ratings"
    __table_args__ = (
        CheckConstraint("stars BETWEEN 1 AND 5", name="ck_vibe_peer_stars_range"),
        UniqueConstraint("rater_id", "project_id", name="uq_vibe_peer_rater_project"),
        Index("ix_vibe_peer_project_id", "project_id"),
        Index("ix_vibe_peer_rater_id", "rater_id"),
    )

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    rater_id = Column(Uuid, ForeignKey("users.id"), nullable=False)
    project_id = Column(Uuid, ForeignKey("vibe_projects.id"), nullable=False)
    stars = Column(SmallInteger, nullable=False)
    note = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
    )


# ---- consent_records ----------------------------------------------------

class ConsentRecord(Base):
    __tablename__ = "consent_records"
    __table_args__ = (
        Index("ix_consent_user_purpose", "user_id", "purpose", "created_at"),
    )

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id = Column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    purpose = Column(String(64), nullable=False)
    granted = Column(Boolean, nullable=False)
    version = Column(String(32), nullable=False)
    ip_addr = Column(String(64), nullable=True)
    user_agent = Column(Text, nullable=True)
    created_at = Column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


# ---- password_reset_tokens ----------------------------------------------

class PasswordResetToken(Base):
    """Single-use, time-bounded password reset token. Stores only
    ``sha256(token)`` — the raw token is delivered to the user once via email
    and is never persisted. A DB leak therefore yields no usable tokens."""

    __tablename__ = "password_reset_tokens"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id = Column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    token_hash = Column(String(64), nullable=False, unique=True)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    used_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


# ---- email_otp_challenges -----------------------------------------------

class EmailOtpChallenge(Base):
    """Short-lived email OTP challenge for verifying email ownership at signup.
    Stores only ``sha256(otp)`` so a DB leak never reveals codes. Each row is
    single-use and capped by attempt count to defeat brute force."""

    __tablename__ = "email_otp_challenges"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id = Column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    otp_hash = Column(String(64), nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    used_at = Column(DateTime(timezone=True), nullable=True)
    attempts = Column(Integer, nullable=False, default=0)
    created_at = Column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )
