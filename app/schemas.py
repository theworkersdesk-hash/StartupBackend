"""V5 Pydantic schemas. No PII exposed in public responses."""
from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Annotated, Any, Optional

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    StringConstraints,
    field_validator,
)

from app.models import (
    ConnectionState,
    IdType,
    StartupStage,
    StartupState,
    Tier,
    UserRole,
    UserState,
    VibeProjectState,
    VibeTier,
)

# ---- auth ---------------------------------------------------------------

# 3–30 chars, lowercase a–z, 0–9, underscore. No leading digit/underscore.
# Chosen deliberately strict so usernames render safely in URLs and emails
# without escaping, and so the case-insensitive uniqueness index is unambiguous.
_USERNAME_PATTERN = r"^[a-z][a-z0-9_]{2,29}$"

Username = Annotated[
    str,
    StringConstraints(min_length=3, max_length=30, pattern=_USERNAME_PATTERN),
]

# Password floor: 8 chars to match the prior contract. The frontend separately
# enforces a stronger UX (min length + matched confirm field). Don't tighten
# the server floor without also bumping the founder/investor signup pages.
Password = Annotated[str, StringConstraints(min_length=8, max_length=128)]


class FounderSignupStep1(BaseModel):
    username: Username
    email: EmailStr
    password: Password
    full_name: Annotated[str, StringConstraints(min_length=2, max_length=120)]
    accepts_personal_email_with_digilocker: bool = False


class FounderSignupStep2(BaseModel):
    id_type: IdType
    id_value: str
    authorized_signatory_pan: Optional[str] = None


class OtpConfirmReq(BaseModel):
    otp_code: str


class FounderSignupStep4(BaseModel):
    name: Annotated[str, StringConstraints(min_length=2, max_length=80)]
    tagline: Optional[Annotated[str, StringConstraints(max_length=140)]] = None
    description: Optional[Annotated[str, StringConstraints(max_length=1000)]] = None
    problem: Optional[Annotated[str, StringConstraints(max_length=600)]] = None
    solution: Optional[Annotated[str, StringConstraints(max_length=600)]] = None
    stage: Optional[StartupStage] = None
    website: Optional[Annotated[str, StringConstraints(max_length=255)]] = None
    founding_date: Optional[date] = None


class FounderSignupStep5(BaseModel):
    primary_bucket: Optional[str] = None
    secondary_buckets: Optional[list[str]] = None


# ---- startups (V5 founder signup steps 3-5 + post-publish) -------------

class StartupDraftResp(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    slug: str
    name: str
    tagline: Optional[str]
    description: Optional[str]
    problem: Optional[str]
    solution: Optional[str]
    stage: Optional[StartupStage]
    website: Optional[str]
    founding_date: Optional[date]
    primary_bucket: Optional[str]
    secondary_buckets: Optional[list[str]]
    bucket_confidence: Optional[float]
    bucket_overridden_by_user: bool
    state: StartupState
    revenue_range: Optional[str] = None
    milestones: Optional[Any] = None


class StartupClassifyResp(BaseModel):
    startup_id: uuid.UUID
    primary_bucket: str
    secondary_buckets: list[str]
    confidence: float
    reasoning: str
    preliminary: bool


class BucketConfirmReq(BaseModel):
    override_bucket: Optional[str] = None
    secondary_buckets: Optional[list[str]] = None
    allow_recomplete: bool = False


class BucketOptionsResp(BaseModel):
    buckets: list[str]


class StartupTractionReq(BaseModel):
    revenue_range: Optional[Annotated[str, StringConstraints(max_length=40)]] = None
    milestones: Optional[list[dict]] = None


class InvestorSignupReq(BaseModel):
    username: Username
    email: EmailStr
    password: Password
    full_name: Annotated[str, StringConstraints(min_length=2, max_length=120)]
    display_name: Annotated[str, StringConstraints(min_length=2, max_length=120)]
    firm_name: Optional[Annotated[str, StringConstraints(max_length=120)]] = None
    firm_url: Optional[Annotated[str, StringConstraints(max_length=255)]] = None
    linkedin_url: Annotated[str, StringConstraints(min_length=4, max_length=255)]
    bio: Optional[Annotated[str, StringConstraints(max_length=1000)]] = None


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    role: UserRole
    state: UserState


# ---- password reset -----------------------------------------------------

class PasswordResetRequest(BaseModel):
    email: EmailStr


class PasswordResetConfirm(BaseModel):
    token: str
    new_password: Password


class EmailOtpVerifyReq(BaseModel):
    otp_code: str = Field(min_length=4, max_length=10)


# ---- identity -----------------------------------------------------------

class IdentityVerifyReq(BaseModel):
    id_type: IdType
    id_value: str
    authorized_signatory_pan: Optional[str] = None


# ---- startups (public — no founder PII) ---------------------------------

class PublicStartupSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    slug: str
    name: str
    tagline: Optional[str]
    stage: Optional[StartupStage]
    primary_bucket: Optional[str]
    secondary_buckets: Optional[list[str]]
    published_tier: Optional[Tier]
    published_at: Optional[datetime]


class VerifiedFounderBadge(BaseModel):
    """V5: the *only* founder-side info exposed publicly. No name, no email."""
    id_type: Optional[IdType]
    verified_at: Optional[datetime]


class PublicStartupDetail(PublicStartupSummary):
    description: Optional[str]
    problem: Optional[str]
    solution: Optional[str]
    website: Optional[str]
    founding_date: Optional[date]
    bucket_confidence: Optional[float]
    milestones: Optional[Any]
    revenue_range: Optional[str]
    verified_founder: VerifiedFounderBadge


# ---- submissions --------------------------------------------------------

class SubmissionCreateReq(BaseModel):
    startup_id: uuid.UUID


class SubmissionStatusResp(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    state: str
    eta_seconds: Optional[int] = None
    progress_phase: Optional[str] = None


class PublishDecisionReq(BaseModel):
    publish: bool


# ---- connections --------------------------------------------------------

class InterestRequest(BaseModel):
    startup_id: uuid.UUID
    message: Annotated[str, StringConstraints(min_length=50, max_length=500)]


class ConnectionRateInfo(BaseModel):
    daily_used: int
    daily_limit: int
    daily_remaining: int
    weekly_used: int
    weekly_limit: int
    weekly_remaining: int


class ConnectionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    investor_id: uuid.UUID
    startup_id: uuid.UUID
    state: ConnectionState
    created_at: datetime


class InvestorSnippet(BaseModel):
    """Visible to founders deciding whether to reply. No founder side included."""
    user_id: uuid.UUID
    display_name: str
    firm_name: Optional[str]
    linkedin_url: str
    response_rate_lifetime: Optional[float]


class FounderInboxItem(BaseModel):
    connection_id: uuid.UUID
    startup_id: uuid.UUID
    startup_name: str
    state: ConnectionState
    message: str
    created_at: datetime
    email_dispatched_at: Optional[datetime]
    email_delivered_at: Optional[datetime]
    responded_at: Optional[datetime]
    investor: InvestorSnippet


class InvestorHistoryItem(BaseModel):
    connection_id: uuid.UUID
    startup_id: uuid.UUID
    startup_name: str
    startup_slug: str
    state: ConnectionState
    message: str
    created_at: datetime
    email_dispatched_at: Optional[datetime]
    responded_at: Optional[datetime]


class FounderProfileResp(BaseModel):
    """Returned ONLY to the founder themselves — contains decrypted PII."""
    user_id: uuid.UUID
    full_name: Optional[str]
    email: Optional[str]
    state: UserState
    identity_verified_at: Optional[datetime]
    identity_type: Optional[IdType]


class InvestorProfileResp(BaseModel):
    """Returned ONLY to the investor themselves — contains decrypted PII."""
    user_id: uuid.UUID
    full_name: Optional[str]
    email: Optional[str]
    display_name: str
    firm_name: Optional[str]
    firm_url: Optional[str]
    linkedin_url: str
    bio: Optional[str]
    total_interests_sent: int
    total_responses_received: int
    response_rate_lifetime: Optional[float]
    response_rate_30d: Optional[float]


class FounderSubmissionStatus(BaseModel):
    submission_id: uuid.UUID
    startup_id: uuid.UUID
    state: str
    submitted_at: Optional[datetime]
    scored_at: Optional[datetime]
    published_at: Optional[datetime]
    tier: Optional[Tier]
    ledger: list[dict]


# ---- investor public profile --------------------------------------------

class PublicInvestorProfile(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    user_id: uuid.UUID
    display_name: str
    firm_name: Optional[str]
    firm_url: Optional[str]
    linkedin_url: str
    bio: Optional[str]
    total_interests_sent: int
    response_rate_lifetime: Optional[float]


# ---- DSR / grievance / takedown (DPDP + IT Rules 2021) ------------------

class GrievanceRequest(BaseModel):
    """IT Rules 2021 grievance officer submission (UND-089).

    `category` is a free-form tag picked by the founder/investor; UI offers
    a fixed set but the backend accepts any short string so we can evolve
    categories without a release.
    """
    category: Annotated[str, StringConstraints(min_length=2, max_length=40)]
    summary: Annotated[str, StringConstraints(min_length=10, max_length=300)]
    details: Optional[Annotated[str, StringConstraints(max_length=4000)]] = None


class TakedownRequest(BaseModel):
    """Third-party / IP / unlawful-content takedown report.

    `target_type` is one of `startup`, `investor`, `connection_message`.
    """
    target_type: Annotated[str, StringConstraints(min_length=2, max_length=40)]
    target_id: uuid.UUID
    reason: Annotated[str, StringConstraints(min_length=10, max_length=1000)]

    @field_validator("target_type")
    @classmethod
    def _allowed_target(cls, v: str) -> str:
        allowed = {"startup", "investor", "connection_message"}
        if v not in allowed:
            raise ValueError(f"target_type must be one of {sorted(allowed)}")
        return v


# ---- vibe coder ---------------------------------------------------------

class VibeCoderSignupReq(BaseModel):
    username: Username
    email: EmailStr
    password: Password
    display_name: Annotated[str, StringConstraints(min_length=2, max_length=120)]
    github_handle: Optional[Annotated[str, StringConstraints(max_length=60)]] = None
    bio: Optional[Annotated[str, StringConstraints(max_length=1000)]] = None


class VibeCoderPanVerifyReq(BaseModel):
    pan: Annotated[str, StringConstraints(min_length=10, max_length=10)]


class VibeCoderGithubVerifyReq(BaseModel):
    oauth_code: str


class VibeCoderProfileResp(BaseModel):
    """Returned only to the vibe coder themselves — surface their own state."""
    user_id: uuid.UUID
    display_name: str
    github_handle: Optional[str]
    github_verified_at: Optional[datetime]
    pan_verified_at: Optional[datetime]
    bio: Optional[str]
    project_count: int


class PublicVibeCoderProfile(BaseModel):
    """Public surface — named (unlike founders), no email/PAN."""
    user_id: uuid.UUID
    display_name: str
    github_handle: Optional[str]
    bio: Optional[str]
    github_verified_at: Optional[datetime]
    project_count: int


# Project name is immutable post-insert; only description (and a few non-name
# fields) can be patched after creation.
class VibeProjectCreateReq(BaseModel):
    name: Annotated[str, StringConstraints(min_length=2, max_length=120)]
    description: Optional[Annotated[str, StringConstraints(max_length=2000)]] = None
    github_repo_url: Optional[Annotated[str, StringConstraints(max_length=255)]] = None
    live_url: Optional[Annotated[str, StringConstraints(max_length=255)]] = None
    tech_stack: Optional[list[Annotated[str, StringConstraints(max_length=40)]]] = None


class VibeProjectPatchReq(BaseModel):
    """Per spec, only description (and optional URL/stack metadata) is mutable.
    Name changes are rejected at the API layer and at the DB trigger.
    """
    description: Optional[Annotated[str, StringConstraints(max_length=2000)]] = None
    github_repo_url: Optional[Annotated[str, StringConstraints(max_length=255)]] = None
    live_url: Optional[Annotated[str, StringConstraints(max_length=255)]] = None
    tech_stack: Optional[list[Annotated[str, StringConstraints(max_length=40)]]] = None


class VibeProjectResp(BaseModel):
    """Vibe coder's own view of one of their projects."""
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    vibe_coder_id: uuid.UUID
    sequence_no: int
    slug: str
    name: str
    description: Optional[str]
    github_repo_url: Optional[str]
    live_url: Optional[str]
    tech_stack: Optional[list[str]]
    state: VibeProjectState
    published_tier: Optional[VibeTier]
    submitted_at: Optional[datetime]
    scored_at: Optional[datetime]
    published_at: Optional[datetime]
    created_at: datetime


class VibeProjectStatusResp(BaseModel):
    id: uuid.UUID
    state: VibeProjectState
    eta_seconds: Optional[int] = None
    progress_phase: Optional[str] = None


class PublicVibeProjectSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    slug: str
    name: str
    description: Optional[str]
    tech_stack: Optional[list[str]]
    published_tier: Optional[VibeTier]
    published_at: Optional[datetime]
    vibe_coder: PublicVibeCoderProfile
    peer_stars_avg: Optional[float] = None
    peer_raters_count: int = 0


class PublicVibeProjectDetail(PublicVibeProjectSummary):
    github_repo_url: Optional[str]
    live_url: Optional[str]
    # AI verdict and peer signal are surfaced separately, per spec.
    ai_tier: Optional[VibeTier]
    ai_rubric: Optional[Any] = None


class PeerRatingReq(BaseModel):
    project_id: uuid.UUID
    stars: int
    note: Optional[Annotated[str, StringConstraints(max_length=500)]] = None

    @field_validator("stars")
    @classmethod
    def _stars_range(cls, v: int) -> int:
        if v < 1 or v > 5:
            raise ValueError("stars must be between 1 and 5")
        return v


class PeerRatingResp(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    rater_id: uuid.UUID
    project_id: uuid.UUID
    stars: int
    note: Optional[str]
    created_at: datetime


class PeerRatingAggregate(BaseModel):
    project_id: uuid.UUID
    stars_avg: Optional[float]
    raters_count: int


# ---- support tickets ----------------------------------------------------

class SupportTicketCreate(BaseModel):
    """All three fields are mandatory."""

    email: EmailStr
    issue: Annotated[str, StringConstraints(min_length=3, max_length=200)]
    description: Annotated[str, StringConstraints(min_length=10, max_length=4000)]


class SupportTicketAdminNote(BaseModel):
    note: str
    by: str
    at: datetime


class SupportTicketOut(BaseModel):
    ticket_id: str
    user_id: str
    role: str
    user_info: dict[str, Any]
    email: EmailStr
    issue: str
    description: str
    status: str
    admin_notes: list[SupportTicketAdminNote] = []
    created_at: datetime
    updated_at: datetime
    resolved_at: Optional[datetime] = None
    closed_at: Optional[datetime] = None


class SupportTicketAdminAction(BaseModel):
    """Admin action: change status and/or attach an internal note. At least one
    of the two must be present."""

    status: Optional[Annotated[str, StringConstraints(max_length=20)]] = None
    note: Optional[Annotated[str, StringConstraints(min_length=1, max_length=2000)]] = None
