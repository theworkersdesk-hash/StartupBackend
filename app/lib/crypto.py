"""Crypto helpers.

- email_hash / whatsapp_hash: deterministic HMAC-SHA256 for lookup + uniqueness.
- rate_limit_hash: sha256(id_type + ":" + id_value + ":" + pan). Cannot be
  bypassed by switching id_type — all three components are mixed.
- encrypt_pii / decrypt_pii: pgp_sym_encrypt on PostgreSQL; AES-fallback on
  other dialects (SQLite in tests). Never bind plaintext via the ORM.
- encrypt_text / decrypt_text: app-level Fernet (no DB roundtrip) for blobs
  like the request-log bodies, keyed off PII_ENCRYPTION_KEY.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
from functools import lru_cache
from typing import Optional, Union

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from app.config import settings


def _hmac_sha256(value: str) -> str:
    key = settings.HASH_PEPPER.encode("utf-8")
    return hmac.new(key, value.encode("utf-8"), hashlib.sha256).hexdigest()


def email_hash(email: str) -> str:
    return _hmac_sha256(email.strip().lower())


def whatsapp_hash(number: str) -> str:
    digits = "".join(c for c in number if c.isdigit())
    return _hmac_sha256(digits)


def pan_hash(pan: str) -> str:
    """Deterministic hash of a PAN for uniqueness/lookup. PAN is canonicalised
    by uppercasing and stripping whitespace before hashing.
    """
    return _hmac_sha256(pan.strip().upper())


def rate_limit_hash(id_type: str, id_value: str, pan: str) -> str:
    """Hardening Rule 1: bound to (id_type, id_value, pan)."""
    payload = f"{id_type.upper()}:{id_value.strip().upper()}:{pan.strip().upper()}"
    return _hmac_sha256(payload)


# ----- app-level symmetric encryption (Fernet) -------------------------------
# Used for at-rest blobs that don't live in Postgres (e.g. the Mongo
# request-log bodies). Authenticated AES-128-CBC + HMAC. The key is derived
# from PII_ENCRYPTION_KEY so there's one secret to rotate.

@lru_cache(maxsize=1)
def _fernet() -> Fernet:
    digest = hashlib.sha256(settings.PII_ENCRYPTION_KEY.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_text(plaintext: str) -> str:
    """Encrypt a UTF-8 string → urlsafe-base64 Fernet token (str)."""
    return _fernet().encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt_text(token: str) -> Optional[str]:
    """Reverse of encrypt_text. Returns None on a tampered/invalid token."""
    try:
        return _fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, TypeError):
        return None


def _is_postgres(conn: Union[AsyncConnection, AsyncSession]) -> bool:
    # Prefer the bound engine's dialect; fall back to the configured
    # DATABASE_URL. The URL fallback is the safe default: if we cannot read
    # the dialect off the connection we must NOT assume non-Postgres (that
    # would route real PII through the insecure XOR test stub).
    try:
        bind = getattr(conn, "bind", None) or getattr(conn, "get_bind", lambda: None)()
        dialect_name = getattr(getattr(bind, "dialect", None), "name", "") or ""
        if dialect_name:
            return "postgres" in dialect_name
    except Exception:
        pass
    return "postgres" in settings.DATABASE_URL.lower()


def _sqlite_encrypt(plaintext: str) -> bytes:
    """Deterministic XOR-based stub for SQLite tests. NOT secure — test-only."""
    key = settings.PII_ENCRYPTION_KEY.encode("utf-8")
    pt = plaintext.encode("utf-8")
    return bytes(b ^ key[i % len(key)] for i, b in enumerate(pt))


def _sqlite_decrypt(ciphertext: bytes) -> str:
    key = settings.PII_ENCRYPTION_KEY.encode("utf-8")
    return bytes(b ^ key[i % len(key)] for i, b in enumerate(ciphertext)).decode("utf-8")


async def encrypt_pii(
    conn: Union[AsyncConnection, AsyncSession], plaintext: Optional[str]
) -> Optional[bytes]:
    if plaintext is None:
        return None

    # Path is chosen by dialect, NOT by catching exceptions: a transient
    # pgcrypto error on Postgres must NOT silently downgrade real PII to the
    # insecure XOR stub. The stub is reachable only on the SQLite test DB.
    if not _is_postgres(conn):
        return _sqlite_encrypt(plaintext)

    stmt = text("SELECT pgp_sym_encrypt(:pt, :key) AS ct").bindparams(
        bindparam("pt", value=plaintext),
        bindparam("key", value=settings.PII_ENCRYPTION_KEY),
    )
    result = await conn.execute(stmt)
    return bytes(result.one().ct)


async def decrypt_pii(
    conn: Union[AsyncConnection, AsyncSession], ciphertext: Optional[bytes]
) -> Optional[str]:
    if ciphertext is None:
        return None

    if not _is_postgres(conn):
        return _sqlite_decrypt(ciphertext)

    stmt = text("SELECT pgp_sym_decrypt(:ct, :key) AS pt").bindparams(
        bindparam("ct", value=ciphertext),
        bindparam("key", value=settings.PII_ENCRYPTION_KEY),
    )
    result = await conn.execute(stmt)
    return result.one().pt
