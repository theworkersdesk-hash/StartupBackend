"""FastAPI dependency injectors for auth and role enforcement."""
from __future__ import annotations

import uuid
from typing import Optional

from fastapi import Cookie, Depends, Header, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth_utils import decode_access_token
from app.database import get_session
from app.models import User, UserRole, UserState


async def get_current_user(
    authorization: Optional[str] = Header(None),
    access_token: Optional[str] = Cookie(None),
    session: AsyncSession = Depends(get_session),
) -> User:
    # Prefer the Authorization header (API clients / tests); fall back to the
    # http-only cookie (browser sessions). The cookie keeps the token out of
    # JavaScript's reach, closing the localStorage session-hijack vector.
    token: Optional[str] = None
    if authorization:
        try:
            scheme, header_token = authorization.split(" ", 1)
            if scheme.lower() != "bearer":
                raise ValueError()
            token = header_token
        except ValueError:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid auth format")
    elif access_token:
        token = access_token

    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")

    payload = decode_access_token(token)
    if payload is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired token")

    user_id_str = payload.get("sub")
    if not user_id_str:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token payload")

    try:
        user_id = uuid.UUID(user_id_str)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token subject")

    result = await session.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found")

    return user


async def get_optional_user(
    authorization: Optional[str] = Header(None),
    session: AsyncSession = Depends(get_session),
) -> Optional[User]:
    if not authorization:
        return None
    try:
        return await get_current_user(authorization=authorization, session=session)
    except HTTPException:
        return None


async def get_current_founder(user: User = Depends(get_current_user)) -> User:
    if user.role != UserRole.FOUNDER:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Requires founder role")
    return user


async def get_current_active_investor(user: User = Depends(get_current_user)) -> User:
    if user.role != UserRole.INVESTOR:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Requires investor role")
    if user.state != UserState.ACTIVE:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Investor account pending admin approval",
        )
    return user


async def get_current_admin(user: User = Depends(get_current_user)) -> User:
    if user.role != UserRole.ADMIN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Requires admin role")
    return user


# Backward-compat aliases used by older routers during migration
get_current_user_from_token = get_current_user
get_optional_user_from_token = get_optional_user
get_current_investor = get_current_active_investor
