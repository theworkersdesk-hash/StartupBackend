"""Cloudflare R2 presigned-upload helper (UND-019, UND-071).

R2 is S3-compatible. Env gate:
- ``R2_ENABLED=false`` (dev): returns a deterministic local mock URL so the
  upload flow is exercisable end-to-end without bucket credentials.
- ``R2_ENABLED=true`` + boto3 + creds: returns a real SigV4 presigned PUT URL
  against the R2 S3 endpoint.

Public contract:
    presign_upload(kind: 'doc'|'video', submission_id, filename) ->
        {"upload_url": str, "object_key": str, "headers": dict, "expires_in": int}
"""
from __future__ import annotations

import hashlib
import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Literal, Optional

from app.config import settings

logger = logging.getLogger(__name__)

_KINDS = {"doc", "video"}
_MAX_DOC_MB = 25
_MAX_VIDEO_MB = 250


def _safe_filename(name: str) -> str:
    base = "".join(c for c in name if c.isalnum() or c in "._-") or "file"
    return base[:120]


def _r2_endpoint() -> str:
    if settings.R2_ENDPOINT:
        return settings.R2_ENDPOINT
    if settings.R2_ACCOUNT_ID:
        return f"https://{settings.R2_ACCOUNT_ID}.r2.cloudflarestorage.com"
    return ""


def _real_presigned_put(key: str, content_type: str, expires_in: int) -> Optional[str]:
    """Return a real SigV4 presigned PUT URL, or None to fall back to the mock."""
    if not settings.R2_ENABLED:
        return None
    if not (settings.R2_ACCESS_KEY_ID and settings.R2_SECRET_ACCESS_KEY and _r2_endpoint()):
        logger.error("R2_ENABLED but credentials/endpoint missing; using mock URL.")
        return None
    try:
        import boto3  # type: ignore
        from botocore.config import Config  # type: ignore

        client = boto3.client(
            "s3",
            endpoint_url=_r2_endpoint(),
            aws_access_key_id=settings.R2_ACCESS_KEY_ID,
            aws_secret_access_key=settings.R2_SECRET_ACCESS_KEY,
            region_name="auto",
            config=Config(signature_version="s3v4"),
        )
        return client.generate_presigned_url(
            "put_object",
            Params={"Bucket": settings.R2_BUCKET, "Key": key, "ContentType": content_type},
            ExpiresIn=expires_in,
        )
    except Exception:  # noqa: BLE001 — never break the upload flow on a signing error
        logger.exception("R2 presign failed; using mock URL.")
        return None


def object_key(kind: str, submission_id: uuid.UUID, filename: str) -> str:
    ts = datetime.now(timezone.utc).strftime("%Y/%m/%d")
    h = hashlib.sha256(f"{submission_id}:{filename}".encode()).hexdigest()[:12]
    return f"submissions/{kind}/{ts}/{submission_id}/{h}-{_safe_filename(filename)}"


def presign_upload(
    *,
    kind: Literal["doc", "video"],
    submission_id: uuid.UUID,
    filename: str,
    content_type: str,
) -> dict:
    if kind not in _KINDS:
        raise ValueError(f"kind must be one of {_KINDS}")
    key = object_key(kind, submission_id, filename)
    max_mb = _MAX_VIDEO_MB if kind == "video" else _MAX_DOC_MB

    signed = _real_presigned_put(key, content_type, 600)
    base = os.environ.get("R2_PUBLIC_BASE", "https://mock-r2.local")
    return {
        "upload_url": signed or f"{base}/upload/{key}",
        "object_key": key,
        "method": "PUT",
        "headers": {"Content-Type": content_type},
        "max_size_bytes": max_mb * 1024 * 1024,
        "expires_in": 600,
    }


def vibe_project_object_key(project_id: uuid.UUID, filename: str) -> str:
    ts = datetime.now(timezone.utc).strftime("%Y/%m/%d")
    h = hashlib.sha256(f"{project_id}:{filename}".encode()).hexdigest()[:12]
    return f"vibe-projects/video/{ts}/{project_id}/{h}-{_safe_filename(filename)}"


def presign_vibe_project_video_upload(
    *,
    project_id: uuid.UUID,
    filename: str,
    content_type: str = "video/mp4",
) -> dict:
    """Presigned PUT for a vibe-coder project's 45s demo video."""
    key = vibe_project_object_key(project_id, filename)
    signed = _real_presigned_put(key, content_type, 600)
    base = os.environ.get("R2_PUBLIC_BASE", "https://mock-r2.local")
    return {
        "upload_url": signed or f"{base}/upload/{key}",
        "object_key": key,
        "method": "PUT",
        "headers": {"Content-Type": content_type},
        "max_size_bytes": _MAX_VIDEO_MB * 1024 * 1024,
        "expires_in": 600,
    }
