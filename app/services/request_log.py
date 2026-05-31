"""Request/response audit logging to MongoDB (`request_logs`).

Captures every API request and its response for audit/debugging. Writes are
fire-and-forget: a Mongo failure (or Mongo being down) must never affect the
user's request.

SECURITY: this log must NOT become a credential/PII leak. Two layers:
  1. Credentials (Authorization/Cookie headers, password/OTP/token/PAN/id_value
     body fields) are REDACTED — never stored, even encrypted. A recoverable
     password in a log is pure liability.
  2. The remaining request/response bodies (which still carry DPDP-regulated
     PII like email / full_name) are stored ENCRYPTED at rest via Fernet
     (`crypto.encrypt_text`), so they're recoverable for audit with the key but
     unreadable to anyone browsing Mongo.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any

from app.auth_utils import decode_access_token
from app.config import settings
from app.database import get_mongo_db
from app.lib.crypto import encrypt_text
from app.services.mongo_repo import REQUEST_LOGS

logger = logging.getLogger(__name__)

_REDACTED = "[REDACTED]"

# Request/response headers that carry secrets — never store their values.
_SENSITIVE_HEADERS = frozenset({
    "authorization",
    "cookie",
    "set-cookie",
    "proxy-authorization",
    "x-api-key",
    "x-auth-token",
})

# Body keys that carry secrets or regulated PII — redact the value, keep the key.
_SENSITIVE_BODY_KEYS = frozenset({
    "password",
    "new_password",
    "current_password",
    "otp",
    "otp_code",
    "token",
    "access_token",
    "refresh_token",
    "reset_token",
    "authorized_signatory_pan",
    "pan",
    "id_value",
})

# Paths we don't log (noise / would break streaming).
_SKIP_PREFIXES = ("/health", "/docs", "/redoc", "/openapi.json", "/favicon")


def should_log(path: str) -> bool:
    if not settings.REQUEST_LOG_ENABLED:
        return False
    if path == "/":
        return False
    if path.endswith("/status/stream"):  # SSE — buffering it would break it
        return False
    return not path.startswith(_SKIP_PREFIXES)


def _redact_headers(headers: dict[str, str]) -> dict[str, str]:
    return {
        k: (_REDACTED if k.lower() in _SENSITIVE_HEADERS else v)
        for k, v in headers.items()
    }


def _redact_body(value: Any) -> Any:
    """Recursively redact sensitive keys in a parsed JSON body."""
    if isinstance(value, dict):
        return {
            k: (_REDACTED if k.lower() in _SENSITIVE_BODY_KEYS else _redact_body(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_redact_body(v) for v in value]
    return value


def _parse_body(raw: bytes, content_type: str) -> Any:
    """Best-effort: parse JSON to a dict (so it's redactable + queryable);
    otherwise return a bounded text/placeholder. Never raises."""
    if not raw:
        return None
    limit = settings.REQUEST_LOG_MAX_BODY_BYTES
    truncated = len(raw) > limit
    snippet = raw[:limit]
    ctype = (content_type or "").lower()

    if "application/json" in ctype:
        try:
            parsed = json.loads(snippet.decode("utf-8", "replace"))
            return _redact_body(parsed)
        except Exception:  # noqa: BLE001 — malformed JSON falls through to text
            pass
    if ctype.startswith("text/") or "json" in ctype or "x-www-form-urlencoded" in ctype:
        text = snippet.decode("utf-8", "replace")
        return {"_text": text, "_truncated": truncated} if truncated else text
    # Binary / unknown (e.g. multipart upload) — don't store the bytes.
    return {"_omitted": f"{ctype or 'binary'} ({len(raw)} bytes)"}


def _encrypt_body(parsed: Any) -> str | None:
    """Serialize a credential-redacted body and encrypt it at rest. Returns
    None for an empty body so the field is simply absent."""
    if parsed is None:
        return None
    try:
        return encrypt_text(json.dumps(parsed, default=str))
    except Exception:  # noqa: BLE001 — never let logging crypto break logging
        logger.exception("request_log: body encryption failed")
        return None


def _extract_user_id(headers: dict[str, str], cookies: dict[str, str]) -> str | None:
    """Pull the user id (JWT `sub`) from the bearer header or the auth cookie.
    Read-only and tolerant — never raises on a malformed/expired token."""
    token: str | None = None
    auth = headers.get("authorization") or headers.get("Authorization")
    if auth and auth.lower().startswith("bearer "):
        token = auth.split(" ", 1)[1].strip()
    if token is None:
        token = cookies.get(settings.AUTH_COOKIE_NAME)
    if not token:
        return None
    payload = decode_access_token(token)
    if not payload:
        return None
    sub = payload.get("sub")
    return str(sub) if sub else None


async def write_log(doc: dict[str, Any]) -> None:
    """Insert one audit doc. Swallows all errors — logging is best-effort."""
    try:
        await get_mongo_db()[REQUEST_LOGS].insert_one(doc)
    except Exception:  # noqa: BLE001
        logger.exception("request_log: write failed for %s", doc.get("path"))


def build_doc(
    *,
    method: str,
    path: str,
    query: str,
    request_headers: dict[str, str],
    request_cookies: dict[str, str],
    request_body: bytes,
    request_content_type: str,
    status_code: int,
    response_headers: dict[str, str],
    response_body: bytes,
    response_content_type: str,
    client_ip: str,
    duration_ms: float,
) -> dict[str, Any]:
    return {
        "method": method,
        "path": path,
        "query": query or None,
        "status_code": status_code,
        "user_id": _extract_user_id(request_headers, request_cookies),
        "client_ip": client_ip,
        "duration_ms": round(duration_ms, 2),
        "request": {
            "headers": _redact_headers(request_headers),
            # Credential-redacted, then Fernet-encrypted at rest. Decrypt with
            # crypto.decrypt_text + json.loads.
            "body_encrypted": _encrypt_body(
                _parse_body(request_body, request_content_type)
            ),
        },
        "response": {
            "headers": _redact_headers(response_headers),
            "body_encrypted": _encrypt_body(
                _parse_body(response_body, response_content_type)
            ),
        },
        "body_enc": "fernet",  # marker: how request/response bodies are stored
        "created_at": datetime.now(timezone.utc),
    }
