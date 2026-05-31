"""Vibe-coder router.

Surface:
- POST   /api/vibe-coder/signup            create a VIBE_CODER account
- GET    /api/vibe-coder/me                own profile (decrypts nothing — no PII stored here yet)
- POST   /api/vibe-coder/me/pan            attach + verify PAN (deterministic hash + encrypted store)
- POST   /api/vibe-coder/me/github         attach + verify GitHub handle (stub for OAuth)
- GET    /api/vibe-coder/projects          list own projects (≤3)
- POST   /api/vibe-coder/projects          create a project (name immutable post-insert)
- GET    /api/vibe-coder/projects/{id}     own project detail
- PATCH  /api/vibe-coder/projects/{id}     update description / urls / tech_stack — name rejected
- POST   /api/vibe-coder/projects/{id}/upload-url   presigned R2 PUT for the demo video
- POST   /api/vibe-coder/projects/{id}/submit       move DRAFT → QUEUED + ledger
- GET    /api/vibe-coder/projects/{id}/status       state + eta hints
- POST   /api/vibe-coder/projects/{id}/hide         force state=HIDDEN (no DELETE allowed)

Peer ratings (vibe coders rate each other):
- POST   /api/vibe-coder/ratings           create/replace own rating for a project (≤3 distinct projects lifetime)
- GET    /api/vibe-coder/ratings/by-me     list own ratings

Public surface:
- GET    /api/vibe-coder/feed              published projects + peer-rating aggregates
- GET    /api/vibe-coder/projects/public/{slug}     public detail
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth_utils import create_access_token, get_password_hash, set_auth_cookies
from app.database import get_session
from app.dependencies import get_current_user
from app.lib.crypto import email_hash, encrypt_pii, pan_hash as pan_hash_fn
from app.models import (
    User,
    UserRole,
    UserState,
    VibeCoderProfile,
    VibeProject,
    VibeProjectLedger,
    VibeProjectPeerRating,
    VibeProjectState,
)
from app.schemas import (
    PeerRatingAggregate,
    PeerRatingReq,
    PeerRatingResp,
    PublicVibeCoderProfile,
    PublicVibeProjectDetail,
    PublicVibeProjectSummary,
    TokenResponse,
    VibeCoderGithubVerifyReq,
    VibeCoderPanVerifyReq,
    VibeCoderProfileResp,
    VibeCoderSignupReq,
    VibeProjectCreateReq,
    VibeProjectPatchReq,
    VibeProjectResp,
    VibeProjectStatusResp,
)
from app.services import vibe_coder as vibe_svc
from app.services.r2_upload import presign_vibe_project_video_upload

router = APIRouter(prefix="/vibe-coder", tags=["vibe-coder"])


# Same status hints as startup submissions, but referencing the vibe-project
# state machine. Surfaces an `eta_seconds` hint for the dashboard poller.
_STATUS_PHASES: dict[str, tuple[str, int]] = {
    "DRAFT": ("draft", 0),
    "QUEUED": ("queued", 900),
    "VALIDATING": ("validating", 600),
    "PROCESSING": ("processing", 420),
    "SCORING": ("scoring", 180),
    "AWAITING_PUBLISH": ("awaiting_publish", 60),
    "PUBLISHED": ("published", 0),
    "HIDDEN": ("hidden", 0),
    "FAILED": ("failed", 0),
    "TIMEOUT": ("timeout", 0),
    "REJECTED": ("rejected", 0),
}


def _require_vibe_coder(user: User) -> None:
    if user.role != UserRole.VIBE_CODER:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Requires vibe coder role",
        )


# ---- signup + profile ---------------------------------------------------

@router.post("/signup", status_code=status.HTTP_201_CREATED, response_model=TokenResponse)
async def signup_vibe_coder(
    req: VibeCoderSignupReq,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> TokenResponse:
    h = email_hash(req.email)
    existing = await session.execute(select(User).where(User.email_hash == h))
    if existing.scalar_one_or_none() is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email already registered")

    taken = await session.execute(
        select(User.id).where(func.lower(User.username) == req.username.lower())
    )
    if taken.scalar_one_or_none() is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Username already taken")

    email_enc = await encrypt_pii(session, req.email)

    user = User(
        role=UserRole.VIBE_CODER,
        # Vibe coders go straight to ACTIVE; GitHub + PAN are required only
        # before submitting a project, not before account creation.
        state=UserState.ACTIVE,
        username=req.username,
        email_encrypted=email_enc,
        email_hash=h,
        password_hash=get_password_hash(req.password),
    )
    session.add(user)
    await session.flush()

    profile = VibeCoderProfile(
        user_id=user.id,
        display_name=req.display_name,
        github_handle=req.github_handle,
        bio=req.bio,
    )
    session.add(profile)
    await session.commit()
    await session.refresh(user)

    token = create_access_token(subject=str(user.id), role=user.role.value)
    set_auth_cookies(response, token)
    return TokenResponse(access_token=token, role=user.role, state=user.state)


async def _load_profile(session: AsyncSession, user_id: uuid.UUID) -> VibeCoderProfile:
    profile = (
        await session.execute(
            select(VibeCoderProfile).where(VibeCoderProfile.user_id == user_id)
        )
    ).scalar_one_or_none()
    if profile is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Profile not found")
    return profile


@router.get("/me", response_model=VibeCoderProfileResp)
async def get_my_profile(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> VibeCoderProfileResp:
    _require_vibe_coder(user)
    profile = await _load_profile(session, user.id)
    project_count = await vibe_svc.count_projects(session, user.id)
    return VibeCoderProfileResp(
        user_id=user.id,
        display_name=profile.display_name,
        github_handle=profile.github_handle,
        github_verified_at=profile.github_verified_at,
        pan_verified_at=profile.pan_verified_at,
        bio=profile.bio,
        project_count=project_count,
    )


@router.post("/me/pan")
async def verify_pan(
    req: VibeCoderPanVerifyReq,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Hash + encrypt the PAN and mark verified.

    This is the API surface the production KYC call will hang off of; right
    now the actual external-API check is a stub and the `pan_verified_at`
    timestamp is set unconditionally once the PAN is stored.
    """
    _require_vibe_coder(user)
    profile = await _load_profile(session, user.id)

    pan = req.pan.strip().upper()
    pan_h = pan_hash_fn(pan)

    # Reject if another vibe coder already verified this PAN.
    other = (
        await session.execute(
            select(VibeCoderProfile.user_id).where(
                VibeCoderProfile.pan_hash == pan_h,
                VibeCoderProfile.user_id != user.id,
            )
        )
    ).scalar_one_or_none()
    if other is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="PAN already verified against another account",
        )

    profile.pan_hash = pan_h
    profile.pan_encrypted = await encrypt_pii(session, pan)
    profile.pan_verified_at = datetime.now(timezone.utc)
    profile.pan_verification_method = "stub"
    await session.commit()
    return {"pan_verified_at": profile.pan_verified_at.isoformat()}


@router.post("/me/github")
async def verify_github(
    req: VibeCoderGithubVerifyReq,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Stub for the GitHub OAuth exchange.

    Production: exchange `oauth_code` for an access token, fetch
    `/user`, store the encrypted token + numeric `id` + handle. For now we
    accept the code as a placeholder and mark verified.
    """
    _require_vibe_coder(user)
    profile = await _load_profile(session, user.id)
    profile.github_verified_at = datetime.now(timezone.utc)
    # Token store is encrypted bytea; stub stores a marker.
    profile.github_oauth_token_enc = await encrypt_pii(session, f"stub:{req.oauth_code[:32]}")
    await session.commit()
    return {"github_verified_at": profile.github_verified_at.isoformat()}


# ---- projects (private to the vibe coder) -------------------------------

def _ledger_row(
    project_id: uuid.UUID, from_state: str | None, to_state: str, *, reason: str = ""
) -> VibeProjectLedger:
    return VibeProjectLedger(
        project_id=project_id,
        from_state=from_state,
        to_state=to_state,
        actor="system",
        reason=reason,
    )


async def _load_own_project(
    session: AsyncSession, user_id: uuid.UUID, project_id: uuid.UUID
) -> VibeProject:
    project = (
        await session.execute(
            select(VibeProject).where(
                VibeProject.id == project_id,
                VibeProject.vibe_coder_id == user_id,
            )
        )
    ).scalar_one_or_none()
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    return project


@router.get("/projects", response_model=list[VibeProjectResp])
async def list_my_projects(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[VibeProject]:
    _require_vibe_coder(user)
    rows = (
        await session.execute(
            select(VibeProject)
            .where(VibeProject.vibe_coder_id == user.id)
            .order_by(VibeProject.sequence_no)
        )
    ).scalars().all()
    return list(rows)


@router.post("/projects", status_code=status.HTTP_201_CREATED, response_model=VibeProjectResp)
async def create_project(
    req: VibeProjectCreateReq,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> VibeProject:
    _require_vibe_coder(user)

    # Service-layer 3-cap pre-check. The DB also enforces this via
    # sequence_no CHECK + UNIQUE — the catch is the safety net.
    if await vibe_svc.count_projects(session, user.id) >= vibe_svc.MAX_PROJECTS_PER_VIBE_CODER:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A vibe coder can hold at most 3 projects.",
        )
    seq = await vibe_svc.next_sequence_no(session, user.id)
    slug = await vibe_svc.make_unique_slug(session, req.name)

    project = VibeProject(
        vibe_coder_id=user.id,
        sequence_no=seq,
        slug=slug,
        name=req.name,
        description=req.description,
        github_repo_url=req.github_repo_url,
        live_url=req.live_url,
        tech_stack=req.tech_stack,
        state=VibeProjectState.DRAFT,
    )
    session.add(project)
    try:
        await session.flush()
    except IntegrityError as e:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Conflicting slot or slug; please retry.",
        ) from e

    session.add(_ledger_row(project.id, None, VibeProjectState.DRAFT.value, reason="created"))
    await session.commit()
    await session.refresh(project)
    return project


@router.get("/projects/{project_id}", response_model=VibeProjectResp)
async def get_my_project(
    project_id: uuid.UUID,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> VibeProject:
    _require_vibe_coder(user)
    return await _load_own_project(session, user.id, project_id)


@router.patch("/projects/{project_id}", response_model=VibeProjectResp)
async def patch_my_project(
    project_id: uuid.UUID,
    req: VibeProjectPatchReq,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> VibeProject:
    """Name is immutable post-insert; description (and a few non-name fields)
    are mutable. We don't accept `name` in the request schema, so the API
    layer rejects any name-change attempt before it can reach the trigger.
    """
    _require_vibe_coder(user)
    project = await _load_own_project(session, user.id, project_id)

    if req.description is not None:
        project.description = req.description
    if req.github_repo_url is not None:
        project.github_repo_url = req.github_repo_url
    if req.live_url is not None:
        project.live_url = req.live_url
    if req.tech_stack is not None:
        project.tech_stack = req.tech_stack

    await session.commit()
    await session.refresh(project)
    return project


@router.post("/projects/{project_id}/upload-url")
async def upload_url(
    project_id: uuid.UUID,
    filename: str,
    content_type: str = "video/mp4",
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    _require_vibe_coder(user)
    project = await _load_own_project(session, user.id, project_id)
    presigned = presign_vibe_project_video_upload(
        project_id=project.id, filename=filename, content_type=content_type
    )
    project.video_r2_key = presigned["object_key"]
    await session.commit()
    return presigned


@router.post("/projects/{project_id}/submit")
async def submit_project(
    project_id: uuid.UUID,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """DRAFT → QUEUED. Requires PAN + GitHub verified and a video uploaded."""
    _require_vibe_coder(user)
    profile = await _load_profile(session, user.id)
    if profile.pan_verified_at is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="PAN must be verified before submitting a project.",
        )
    if profile.github_verified_at is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="GitHub must be verified before submitting a project.",
        )

    project = await _load_own_project(session, user.id, project_id)
    if project.state != VibeProjectState.DRAFT:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Project already in state {project.state.value}.",
        )
    if not project.video_r2_key:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Project video is required before submission.",
        )

    project.state = VibeProjectState.QUEUED
    project.submitted_at = datetime.now(timezone.utc)
    session.add(
        _ledger_row(project.id, VibeProjectState.DRAFT.value, VibeProjectState.QUEUED.value, reason="submitted")
    )
    await session.commit()
    return {"state": project.state.value, "submitted_at": project.submitted_at.isoformat()}


@router.get("/projects/{project_id}/status", response_model=VibeProjectStatusResp)
async def project_status(
    project_id: uuid.UUID,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> VibeProjectStatusResp:
    _require_vibe_coder(user)
    project = await _load_own_project(session, user.id, project_id)
    phase, eta = _STATUS_PHASES.get(project.state.value, ("unknown", 0))
    return VibeProjectStatusResp(
        id=project.id, state=project.state, eta_seconds=eta, progress_phase=phase
    )


@router.post("/projects/{project_id}/hide")
async def hide_project(
    project_id: uuid.UUID,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """No-delete: force state=HIDDEN (DB blocks DELETE entirely)."""
    _require_vibe_coder(user)
    project = await _load_own_project(session, user.id, project_id)
    if project.state == VibeProjectState.HIDDEN:
        return {"state": "HIDDEN"}
    old = project.state.value
    project.state = VibeProjectState.HIDDEN
    session.add(_ledger_row(project.id, old, VibeProjectState.HIDDEN.value, reason="founder_hidden"))
    await session.commit()
    return {"state": "HIDDEN"}


# ---- peer ratings -------------------------------------------------------

@router.post("/ratings", status_code=status.HTTP_201_CREATED, response_model=PeerRatingResp)
async def rate_project(
    req: PeerRatingReq,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> VibeProjectPeerRating:
    """1–5 stars from one vibe coder for another's project.

    Constraints:
    - Only vibe coders may rate.
    - Cannot rate own project.
    - Project must be PUBLISHED.
    - One rating per (rater, project) — DB unique. On conflict we UPDATE.
    - A rater may rate at most 3 distinct projects, lifetime.
    """
    _require_vibe_coder(user)

    project = (
        await session.execute(select(VibeProject).where(VibeProject.id == req.project_id))
    ).scalar_one_or_none()
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    if project.vibe_coder_id == user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot rate your own project.",
        )
    if project.state != VibeProjectState.PUBLISHED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only PUBLISHED projects can be rated.",
        )

    # Existing rating? → update in place (no new "distinct project" counted).
    existing = (
        await session.execute(
            select(VibeProjectPeerRating).where(
                VibeProjectPeerRating.rater_id == user.id,
                VibeProjectPeerRating.project_id == req.project_id,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        existing.stars = req.stars
        existing.note = req.note
        await session.commit()
        await session.refresh(existing)
        return existing

    # New rating: enforce the 3-distinct-projects cap.
    rated = await vibe_svc.distinct_projects_rated_by(session, user.id)
    if rated >= vibe_svc.MAX_DISTINCT_PROJECTS_RATED_PER_PEER:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A vibe coder may rate at most 3 distinct projects.",
        )

    rating = VibeProjectPeerRating(
        rater_id=user.id,
        project_id=req.project_id,
        stars=req.stars,
        note=req.note,
    )
    session.add(rating)
    try:
        await session.commit()
    except IntegrityError as e:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Duplicate rating."
        ) from e
    await session.refresh(rating)
    return rating


@router.get("/ratings/by-me", response_model=list[PeerRatingResp])
async def my_ratings(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[VibeProjectPeerRating]:
    _require_vibe_coder(user)
    rows = (
        await session.execute(
            select(VibeProjectPeerRating)
            .where(VibeProjectPeerRating.rater_id == user.id)
            .order_by(VibeProjectPeerRating.created_at.desc())
        )
    ).scalars().all()
    return list(rows)


@router.get("/ratings/aggregate/{project_id}", response_model=PeerRatingAggregate)
async def rating_aggregate(
    project_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> PeerRatingAggregate:
    row = (
        await session.execute(
            select(
                func.avg(VibeProjectPeerRating.stars),
                func.count(VibeProjectPeerRating.id),
            ).where(VibeProjectPeerRating.project_id == project_id)
        )
    ).one()
    avg, n = row
    return PeerRatingAggregate(
        project_id=project_id,
        stars_avg=float(avg) if avg is not None else None,
        raters_count=int(n),
    )


# ---- public surface -----------------------------------------------------

async def _public_coder(session: AsyncSession, user_id: uuid.UUID) -> PublicVibeCoderProfile:
    profile = (
        await session.execute(
            select(VibeCoderProfile).where(VibeCoderProfile.user_id == user_id)
        )
    ).scalar_one_or_none()
    project_count = await vibe_svc.count_projects(session, user_id)
    if profile is None:
        return PublicVibeCoderProfile(
            user_id=user_id,
            display_name="(unknown)",
            github_handle=None,
            bio=None,
            github_verified_at=None,
            project_count=project_count,
        )
    return PublicVibeCoderProfile(
        user_id=profile.user_id,
        display_name=profile.display_name,
        github_handle=profile.github_handle,
        bio=profile.bio,
        github_verified_at=profile.github_verified_at,
        project_count=project_count,
    )


async def _peer_agg(
    session: AsyncSession, project_id: uuid.UUID
) -> tuple[float | None, int]:
    row = (
        await session.execute(
            select(
                func.avg(VibeProjectPeerRating.stars),
                func.count(VibeProjectPeerRating.id),
            ).where(VibeProjectPeerRating.project_id == project_id)
        )
    ).one()
    avg, n = row
    return (float(avg) if avg is not None else None, int(n))


@router.get("/feed", response_model=list[PublicVibeProjectSummary])
async def public_feed(
    limit: int = 20,
    offset: int = 0,
    session: AsyncSession = Depends(get_session),
) -> list[PublicVibeProjectSummary]:
    limit = max(1, min(50, limit))
    rows = (
        await session.execute(
            select(VibeProject)
            .where(VibeProject.state == VibeProjectState.PUBLISHED)
            .order_by(VibeProject.published_at.desc().nulls_last())
            .limit(limit)
            .offset(offset)
        )
    ).scalars().all()

    out: list[PublicVibeProjectSummary] = []
    for p in rows:
        coder = await _public_coder(session, p.vibe_coder_id)
        avg, n = await _peer_agg(session, p.id)
        out.append(
            PublicVibeProjectSummary(
                id=p.id,
                slug=p.slug,
                name=p.name,
                description=p.description,
                tech_stack=p.tech_stack,
                published_tier=p.published_tier,
                published_at=p.published_at,
                vibe_coder=coder,
                peer_stars_avg=avg,
                peer_raters_count=n,
            )
        )
    return out


@router.get("/projects/public/{slug}", response_model=PublicVibeProjectDetail)
async def public_project(
    slug: str,
    session: AsyncSession = Depends(get_session),
) -> PublicVibeProjectDetail:
    project = (
        await session.execute(
            select(VibeProject).where(
                VibeProject.slug == slug,
                VibeProject.state == VibeProjectState.PUBLISHED,
            )
        )
    ).scalar_one_or_none()
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")

    coder = await _public_coder(session, project.vibe_coder_id)
    avg, n = await _peer_agg(session, project.id)
    # AI rubric/tier are surfaced separately from peer signal, per spec.
    return PublicVibeProjectDetail(
        id=project.id,
        slug=project.slug,
        name=project.name,
        description=project.description,
        tech_stack=project.tech_stack,
        published_tier=project.published_tier,
        published_at=project.published_at,
        vibe_coder=coder,
        peer_stars_avg=avg,
        peer_raters_count=n,
        github_repo_url=project.github_repo_url,
        live_url=project.live_url,
        ai_tier=project.published_tier,
        ai_rubric=None,
    )
