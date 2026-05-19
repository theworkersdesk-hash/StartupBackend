"""Auth router: founder + investor signup, unified login."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth_utils import create_access_token, get_password_hash, verify_password
from app.database import get_session
from app.dependencies import get_current_user
from app.lib.crypto import email_hash, encrypt_pii
from app.models import InvestorProfile, User, UserRole, UserState
from app.schemas import (
    FounderSignupStep1,
    InvestorSignupReq,
    LoginRequest,
    TokenResponse,
)

router = APIRouter(prefix="/auth", tags=["auth"])

FREE_EMAIL_DOMAINS = frozenset({
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com",
    "yahoo.com", "yahoo.co.in", "ymail.com", "protonmail.com", "pm.me",
    "icloud.com", "me.com", "mac.com", "rediffmail.com", "aol.com",
})


def _is_free_email(email: str) -> bool:
    domain = email.rsplit("@", 1)[-1].lower()
    return domain in FREE_EMAIL_DOMAINS


@router.post("/signup/founder", status_code=status.HTTP_201_CREATED)
async def signup_founder(
    req: FounderSignupStep1,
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

    h = email_hash(req.email)
    existing = await session.execute(select(User).where(User.email_hash == h))
    if existing.scalar_one_or_none() is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email already registered")

    email_enc = await encrypt_pii(session, req.email)
    name_enc = await encrypt_pii(session, req.full_name)

    user = User(
        role=UserRole.FOUNDER,
        state=UserState.PENDING_EMAIL,
        email_encrypted=email_enc,
        email_hash=h,
        full_name_encrypted=name_enc,
        password_hash=get_password_hash(req.password),
    )
    session.add(user)
    await session.commit()
    await session.refresh(user)

    token = create_access_token(subject=str(user.id), role=user.role.value)
    return TokenResponse(access_token=token, role=user.role, state=user.state)


@router.post("/signup/investor", status_code=status.HTTP_201_CREATED)
async def signup_investor(
    req: InvestorSignupReq,
    session: AsyncSession = Depends(get_session),
) -> TokenResponse:
    h = email_hash(req.email)
    existing = await session.execute(select(User).where(User.email_hash == h))
    if existing.scalar_one_or_none() is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email already registered")

    email_enc = await encrypt_pii(session, req.email)
    name_enc = await encrypt_pii(session, req.full_name)

    user = User(
        role=UserRole.INVESTOR,
        state=UserState.PENDING_ADMIN_APPROVAL,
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
    return TokenResponse(access_token=token, role=user.role, state=user.state)


@router.post("/login")
async def login(
    req: LoginRequest,
    session: AsyncSession = Depends(get_session),
) -> TokenResponse:
    h = email_hash(req.email)
    result = await session.execute(select(User).where(User.email_hash == h))
    user = result.scalar_one_or_none()

    if user is None or not user.password_hash or not verify_password(req.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
        )

    token = create_access_token(subject=str(user.id), role=user.role.value)
    return TokenResponse(access_token=token, role=user.role, state=user.state)


@router.post("/logout")
async def logout(_user: User = Depends(get_current_user)) -> dict:
    # JWTs are stateless — client discards the token
    return {"message": "Logged out"}
