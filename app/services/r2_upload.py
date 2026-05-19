"""Cloudflare R2 presigned-upload helper (UND-019, UND-071).

R2 is S3-compatible; once boto3 + bucket creds are wired in this module owns
the signing call. Until then this stub produces a deterministic local URL so
the upload flow is exercisable end-to-end.

Public contract:
    presign_upload(kind: 'doc'|'video', submission_id, filename) ->
        {"upload_url": str, "object_key": str, "headers": dict, "expires_in": int}
"""
from __future__ import annotations

import hashlib
import os
import uuid
from datetime import datetime, timezone
from typing import Literal

_KINDS = {"doc", "video"}
_MAX_DOC_MB = 25
_MAX_VIDEO_MB = 250


def _safe_filename(name: str) -> str:
    base = "".join(c for c in name if c.isalnum() or c in "._-") or "file"
    return base[:120]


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

    base = os.environ.get("R2_PUBLIC_BASE", "https://mock-r2.local")
    return {
        "upload_url": f"{base}/upload/{key}",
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
    base = os.environ.get("R2_PUBLIC_BASE", "https://mock-r2.local")
    return {
        "upload_url": f"{base}/upload/{key}",
        "object_key": key,
        "method": "PUT",
        "headers": {"Content-Type": content_type},
        "max_size_bytes": _MAX_VIDEO_MB * 1024 * 1024,
        "expires_in": 600,
    }
