from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import bcrypt
from fastapi import Response
from jose import JWTError, jwt

from app.config import settings

# Readable (NON-httpOnly) hint cookie. Holds no secret — just a flag the SPA
# can read to know a session exists, so the auth token itself stays httpOnly
# and out of reach of JavaScript / XSS.
AUTH_HINT_COOKIE = "ud_authed"


def _truncate(password: str) -> bytes:
    # bcrypt has a 72-byte input limit. Truncate to stay compatible.
    return password.encode("utf-8")[:72]


def verify_password(plain: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(_truncate(plain), hashed.encode("utf-8"))
    except ValueError:
        return False


def get_password_hash(password: str) -> str:
    return bcrypt.hashpw(_truncate(password), bcrypt.gensalt()).decode("utf-8")


def create_access_token(subject: str, role: str) -> str:
    expire = datetime.now(timezone.utc) + timedelta(minutes=settings.JWT_EXPIRE_MINUTES)
    payload = {"sub": subject, "role": role, "exp": expire}
    return jwt.encode(payload, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)


def decode_access_token(token: str) -> dict[str, Any] | None:
    try:
        return jwt.decode(token, settings.JWT_SECRET, algorithms=[settings.JWT_ALGORITHM])
    except JWTError:
        return None


def set_auth_cookies(response: Response, token: str) -> None:
    """Issue the JWT as an http-only cookie (XSS-safe) plus a readable hint
    cookie. Call this on every endpoint that mints a token."""
    max_age = settings.JWT_EXPIRE_MINUTES * 60
    response.set_cookie(
        key=settings.AUTH_COOKIE_NAME,
        value=token,
        max_age=max_age,
        httponly=True,
        secure=settings.cookie_secure,
        samesite=settings.AUTH_COOKIE_SAMESITE,
        path="/",
    )
    response.set_cookie(
        key=AUTH_HINT_COOKIE,
        value="1",
        max_age=max_age,
        httponly=False,
        secure=settings.cookie_secure,
        samesite=settings.AUTH_COOKIE_SAMESITE,
        path="/",
    )


def clear_auth_cookies(response: Response) -> None:
    response.delete_cookie(settings.AUTH_COOKIE_NAME, path="/")
    response.delete_cookie(AUTH_HINT_COOKIE, path="/")
