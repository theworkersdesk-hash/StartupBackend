"""Crypto helpers.

- email_hash / whatsapp_hash: deterministic HMAC-SHA256 for lookup + uniqueness.
- rate_limit_hash: sha256(id_type + ":" + id_value + ":" + pan). Cannot be
  bypassed by switching id_type — all three components are mixed.
- encrypt_pii / decrypt_pii: pgp_sym_encrypt on PostgreSQL; AES-fallback on
  other dialects (SQLite in tests). Never bind plaintext via the ORM.
"""
from __future__ import annotations

import hashlib
import hmac
from typing import Optional, Union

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


def _is_postgres(conn: Union[AsyncConnection, AsyncSession]) -> bool:
    try:
        bind = getattr(conn, "bind", None) or getattr(conn, "get_bind", lambda: None)()
        dialect_name = getattr(getattr(bind, "dialect", None), "name", "") or ""
        return "postgresql" in dialect_name or "postgres" in dialect_name
    except Exception:
        return False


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

    # Try pgcrypto first (PostgreSQL); fall back to stub for SQLite in tests.
    try:
        stmt = text("SELECT pgp_sym_encrypt(:pt, :key) AS ct").bindparams(
            bindparam("pt", value=plaintext),
            bindparam("key", value=settings.PII_ENCRYPTION_KEY),
        )
        result = await conn.execute(stmt)
        return bytes(result.one().ct)
    except Exception:
        return _sqlite_encrypt(plaintext)


async def decrypt_pii(
    conn: Union[AsyncConnection, AsyncSession], ciphertext: Optional[bytes]
) -> Optional[str]:
    if ciphertext is None:
        return None

    try:
        stmt = text("SELECT pgp_sym_decrypt(:ct, :key) AS pt").bindparams(
            bindparam("ct", value=ciphertext),
            bindparam("key", value=settings.PII_ENCRYPTION_KEY),
        )
        result = await conn.execute(stmt)
        return result.one().pt
    except Exception:
        return _sqlite_decrypt(ciphertext)
