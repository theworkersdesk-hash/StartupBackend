"""Auth router: founder + investor signup, unified login."""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import logging
import re
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth_utils import (
    clear_auth_cookies,
    create_access_token,
    get_password_hash,
    set_auth_cookies,
    verify_password,
)
from app.config import settings
from app.database import get_session
from app.dependencies import get_current_user
from app.lib.crypto import decrypt_pii, email_hash, encrypt_pii
from app.services import redis_cache
from app.models import (
    EmailOtpChallenge,
    InvestorProfile,
    PasswordResetToken,
    User,
    UserRole,
    UserState,
)
from app.schemas import (
    EmailOtpVerifyReq,
    FounderSignupStep1,
    InvestorSignupReq,
    LoginRequest,
    PasswordResetConfirm,
    PasswordResetRequest,
    TokenResponse,
)
from app.services.email_relay import send_email_otp, send_password_reset_email

logger = logging.getLogger(__name__)

PASSWORD_RESET_TTL_MINUTES = 60
EMAIL_OTP_TTL_MINUTES = 10
EMAIL_OTP_MAX_ATTEMPTS = 5

router = APIRouter(prefix="/auth", tags=["auth"])

# Brute-force throttles (fixed-window, fail-open). Keyed by client IP and, for
# login, additionally by the targeted email hash so one attacker can't lock out
# a victim while still capping credential-stuffing.
_LOGIN_MAX_PER_WINDOW = 10
_LOGIN_WINDOW_SECONDS = 5 * 60
_RESET_MAX_PER_WINDOW = 5
_RESET_WINDOW_SECONDS = 60 * 60
_OTP_SEND_MAX_PER_WINDOW = 5
_OTP_SEND_WINDOW_SECONDS = 60 * 60


def _trusted_proxy_networks() -> list[ipaddress._BaseNetwork]:
    nets: list[ipaddress._BaseNetwork] = []
    for cidr in settings.trusted_proxy_cidrs:
        try:
            nets.append(ipaddress.ip_network(cidr, strict=False))
        except ValueError:
            logger.warning("Ignoring invalid TRUSTED_PROXY_CIDRS entry: %r", cidr)
    return nets


def _in_trusted_proxies(ip: str, nets: list[ipaddress._BaseNetwork]) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(addr in net for net in nets)


def _client_ip(request: Request) -> str:
    """Resolve the client IP for rate limiting.

    X-Forwarded-For is attacker-controlled, so it is honoured ONLY when the
    direct socket peer is a configured trusted proxy. We then take the
    right-most hop that is NOT itself a trusted proxy (the address the trusted
    edge actually saw). With no trusted proxies configured (the default), the
    header is ignored entirely and the socket peer is used.
    """
    peer = request.client.host if request.client else "unknown"
    nets = _trusted_proxy_networks()
    if not nets or peer == "unknown" or not _in_trusted_proxies(peer, nets):
        return peer

    fwd = request.headers.get("x-forwarded-for")
    if not fwd:
        return peer
    for hop in reversed([h.strip() for h in fwd.split(",") if h.strip()]):
        if not _in_trusted_proxies(hop, nets):
            return hop
    return peer


async def _throttle(key: str, *, limit: int, window_seconds: int, detail: str) -> None:
    allowed = await redis_cache.rate_limit_hit(key, limit=limit, window_seconds=window_seconds)
    if not allowed:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=detail)

FREE_EMAIL_DOMAINS = frozenset({
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com",
    "yahoo.com", "yahoo.co.in", "ymail.com", "protonmail.com", "pm.me",
    "icloud.com", "me.com", "mac.com", "rediffmail.com", "aol.com",
})

# Mirror of the Pydantic Username pattern. Kept in sync deliberately: this
# router validates the cheap availability endpoint without needing the full
# signup schema, and a mismatch here would let invalid handles pass the
# availability probe and then 422 the signup.
_USERNAME_RE = re.compile(r"^[a-z][a-z0-9_]{2,29}$")


def _is_free_email(email: str) -> bool:
    domain = email.rsplit("@", 1)[-1].lower()
    return domain in FREE_EMAIL_DOMAINS


async def _username_taken(session: AsyncSession, username: str) -> bool:
    # LOWER(username) matches the functional unique index from migration 0006.
    res = await session.execute(
        select(User.id).where(func.lower(User.username) == username.lower())
    )
    return res.scalar_one_or_none() is not None


@router.post("/signup/founder", status_code=status.HTTP_201_CREATED)
async def signup_founder(
    req: FounderSignupStep1,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> TokenResponse:
    # Rule 8: reject free-email unless founder explicitly opts for DigiLocker fallback
    if _is_free_email(req.email) and not req.accepts_personal_email_with_digilocker:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "Work-domain email required for founders. "
                "Pass accepts_personal_email_with_digilocker=true to use a personal email "
                "with mandatory DigiLocker + PAN verification."
            ),
        )

    # Rule 8: deliverability pre-check (reject invalid / catch-all / disposable).
    # Env-gated: no-op when EMAIL_VERIFY_ENABLED=false (dev/test).
    from app.integrations import email_verify

    deliverability = await email_verify.check_deliverability(req.email)
    if not deliverability.deliverable:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Email failed deliverability check (status: {deliverability.status}).",
        )

    h = email_hash(req.email)
    existing = await session.execute(select(User).where(User.email_hash == h))
    if existing.scalar_one_or_none() is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email already registered")

    if await _username_taken(session, req.username):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Username already taken")

    email_enc = await encrypt_pii(session, req.email)
    name_enc = await encrypt_pii(session, req.full_name)

    user = User(
        role=UserRole.FOUNDER,
        state=UserState.PENDING_EMAIL,
        username=req.username,
        email_encrypted=email_enc,
        email_hash=h,
        full_name_encrypted=name_enc,
        password_hash=get_password_hash(req.password),
    )
    session.add(user)
    await session.commit()
    await session.refresh(user)

    token = create_access_token(subject=str(user.id), role=user.role.value)
    set_auth_cookies(response, token)
    return TokenResponse(access_token=token, role=user.role, state=user.state)


@router.post("/signup/investor", status_code=status.HTTP_201_CREATED)
async def signup_investor(
    req: InvestorSignupReq,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> TokenResponse:
    h = email_hash(req.email)
    existing = await session.execute(select(User).where(User.email_hash == h))
    if existing.scalar_one_or_none() is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email already registered")

    if await _username_taken(session, req.username):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Username already taken")

    email_enc = await encrypt_pii(session, req.email)
    name_enc = await encrypt_pii(session, req.full_name)

    user = User(
        role=UserRole.INVESTOR,
        state=UserState.PENDING_ADMIN_APPROVAL,
        username=req.username,
        email_encrypted=email_enc,
        email_hash=h,
        full_name_encrypted=name_enc,
        password_hash=get_password_hash(req.password),
    )
    session.add(user)
    await session.flush()

    profile = InvestorProfile(
        user_id=user.id,
        display_name=req.display_name,
        firm_name=req.firm_name,
        firm_url=req.firm_url,
        linkedin_url=req.linkedin_url,
        bio=req.bio,
    )
    session.add(profile)
    await session.commit()
    await session.refresh(user)

    token = create_access_token(subject=str(user.id), role=user.role.value)
    set_auth_cookies(response, token)
    return TokenResponse(access_token=token, role=user.role, state=user.state)


@router.post("/login")
async def login(
    req: LoginRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> TokenResponse:
    h = email_hash(req.email)
    await _throttle(
        f"login:ip:{_client_ip(request)}",
        limit=_LOGIN_MAX_PER_WINDOW,
        window_seconds=_LOGIN_WINDOW_SECONDS,
        detail="Too many login attempts. Try again in a few minutes.",
    )
    await _throttle(
        f"login:acct:{h}",
        limit=_LOGIN_MAX_PER_WINDOW,
        window_seconds=_LOGIN_WINDOW_SECONDS,
        detail="Too many login attempts. Try again in a few minutes.",
    )
    result = await session.execute(select(User).where(User.email_hash == h))
    user = result.scalar_one_or_none()

    if user is None or not user.password_hash or not verify_password(req.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
        )

    token = create_access_token(subject=str(user.id), role=user.role.value)
    set_auth_cookies(response, token)
    return TokenResponse(access_token=token, role=user.role, state=user.state)


@router.post("/logout")
async def logout(response: Response, _user: User = Depends(get_current_user)) -> dict:
    # JWTs are stateless — client discards the token; clear the cookies too.
    clear_auth_cookies(response)
    return {"message": "Logged out"}


def _hash_reset_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _hash_otp(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def _generate_otp() -> str:
    """6-digit numeric OTP. ``secrets.randbelow`` is cryptographically strong."""
    return f"{secrets.randbelow(1_000_000):06d}"


def _next_state_after_email_verified(user: User) -> UserState:
    """Decide the post-email-verify state per role. Founders still owe KYC
    before they're ACTIVE; investors land in the admin-approval queue;
    vibe-coders are fully self-serve."""
    if user.role == UserRole.FOUNDER:
        return UserState.PENDING_KYC
    if user.role == UserRole.INVESTOR:
        return UserState.PENDING_ADMIN_APPROVAL
    return UserState.ACTIVE


@router.post("/email-otp/send", status_code=status.HTTP_200_OK)
async def send_email_otp_endpoint(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Generate + mail a fresh 6-digit OTP to the authenticated user's email.
    Idempotent at the user level — any previous unused challenges are wiped
    so resend never leaves stale codes valid."""
    if user.email_verified_at is not None:
        return {"message": "Email already verified.", "already_verified": True}

    await _throttle(
        f"otp-send:user:{user.id}",
        limit=_OTP_SEND_MAX_PER_WINDOW,
        window_seconds=_OTP_SEND_WINDOW_SECONDS,
        detail="Too many code requests. Try again later.",
    )

    # Invalidate prior unused codes for this user.
    from sqlalchemy import delete as _delete

    await session.execute(
        _delete(EmailOtpChallenge).where(
            EmailOtpChallenge.user_id == user.id,
            EmailOtpChallenge.used_at.is_(None),
        )
    )

    code = _generate_otp()
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=EMAIL_OTP_TTL_MINUTES)
    session.add(
        EmailOtpChallenge(
            user_id=user.id,
            otp_hash=_hash_otp(code),
            expires_at=expires_at,
        )
    )
    await session.commit()

    plain_email = await decrypt_pii(session, user.email_encrypted)
    if plain_email is None:
        logger.error("email-otp: missing decrypted email for user=%s", user.id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not read your email address. Contact support.",
        )

    await send_email_otp(
        to_email=plain_email,
        otp_code=code,
        expires_in_minutes=EMAIL_OTP_TTL_MINUTES,
    )
    return {
        "message": "Verification code sent to your email.",
        "expires_in_minutes": EMAIL_OTP_TTL_MINUTES,
    }


@router.post("/email-otp/verify", status_code=status.HTTP_200_OK)
async def verify_email_otp_endpoint(
    req: EmailOtpVerifyReq,
    response: Response,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> TokenResponse:
    """Verify the 6-digit code. Caps attempts per challenge to defeat brute
    force; rotates the user's state forward on success."""
    if user.email_verified_at is not None:
        token = create_access_token(subject=str(user.id), role=user.role.value)
        set_auth_cookies(response, token)
        return TokenResponse(access_token=token, role=user.role, state=user.state)

    result = await session.execute(
        select(EmailOtpChallenge)
        .where(
            EmailOtpChallenge.user_id == user.id,
            EmailOtpChallenge.used_at.is_(None),
        )
        .order_by(EmailOtpChallenge.created_at.desc())
        .limit(1)
    )
    challenge = result.scalar_one_or_none()
    now = datetime.now(timezone.utc)
    if challenge is None or challenge.expires_at <= now:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No active code. Request a new one.",
        )

    if challenge.attempts >= EMAIL_OTP_MAX_ATTEMPTS:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many attempts on this code. Request a new one.",
        )

    submitted_hash = _hash_otp(req.otp_code.strip())
    if not hmac.compare_digest(submitted_hash, challenge.otp_hash):
        challenge.attempts = (challenge.attempts or 0) + 1
        await session.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Incorrect code.",
        )

    challenge.used_at = now
    user.email_verified_at = now
    if user.state == UserState.PENDING_EMAIL:
        user.state = _next_state_after_email_verified(user)
    await session.commit()
    await session.refresh(user)

    token = create_access_token(subject=str(user.id), role=user.role.value)
    set_auth_cookies(response, token)
    return TokenResponse(access_token=token, role=user.role, state=user.state)


@router.post("/forgot-password", status_code=status.HTTP_200_OK)
async def forgot_password(
    req: PasswordResetRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Always returns 200 — never reveals whether the email is registered, to
    block account enumeration. If the account exists, a reset email is queued."""
    await _throttle(
        f"reset:ip:{_client_ip(request)}",
        limit=_RESET_MAX_PER_WINDOW,
        window_seconds=_RESET_WINDOW_SECONDS,
        detail="Too many reset requests. Try again later.",
    )
    generic_response = {
        "message": (
            "If an account exists for that email, a password reset link has been sent."
        )
    }

    h = email_hash(req.email)
    result = await session.execute(select(User).where(User.email_hash == h))
    user = result.scalar_one_or_none()
    if user is None or user.state == UserState.DELETED:
        return generic_response

    raw_token = secrets.token_urlsafe(32)
    token_hash = _hash_reset_token(raw_token)
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=PASSWORD_RESET_TTL_MINUTES)

    session.add(
        PasswordResetToken(
            user_id=user.id,
            token_hash=token_hash,
            expires_at=expires_at,
        )
    )
    await session.commit()

    plain_email = await decrypt_pii(session, user.email_encrypted)
    if plain_email is None:
        logger.warning("password-reset: missing decrypted email for user=%s", user.id)
        return generic_response

    reset_url = f"{settings.WEB_BASE_URL.rstrip('/')}/reset-password?token={raw_token}"
    await send_password_reset_email(
        to_email=plain_email,
        reset_url=reset_url,
        expires_in_minutes=PASSWORD_RESET_TTL_MINUTES,
    )
    return generic_response


@router.post("/reset-password", status_code=status.HTTP_200_OK)
async def reset_password(
    req: PasswordResetConfirm,
    session: AsyncSession = Depends(get_session),
) -> dict:
    token_hash = _hash_reset_token(req.token)
    result = await session.execute(
        select(PasswordResetToken).where(PasswordResetToken.token_hash == token_hash)
    )
    token_row = result.scalar_one_or_none()

    now = datetime.now(timezone.utc)
    if (
        token_row is None
        or token_row.used_at is not None
        or token_row.expires_at <= now
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Reset link is invalid or has expired. Request a new one.",
        )

    user = await session.get(User, token_row.user_id)
    if user is None or user.state == UserState.DELETED:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Reset link is invalid or has expired. Request a new one.",
        )

    user.password_hash = get_password_hash(req.new_password)
    token_row.used_at = now
    await session.commit()

    return {"message": "Password updated. You can now sign in."}


@router.get("/username-available")
async def username_available(
    u: str = Query(..., min_length=3, max_length=30),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Cheap pre-flight check for the signup forms. Returns ``available`` plus
    a ``reason`` when the handle is malformed so the UI can show the right
    error without round-tripping the whole signup payload."""
    candidate = u.strip()
    if not _USERNAME_RE.match(candidate):
        return {
            "available": False,
            "reason": "invalid_format",
        }
    taken = await _username_taken(session, candidate)
    return {"available": not taken, "reason": "taken" if taken else None}
