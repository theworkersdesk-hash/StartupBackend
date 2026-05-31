"""Smoke tests for the vibe-coder router.

The Postgres-only triggers (name-immutable, no-delete) and the partial-unique
sequence index are exercised by integration against the live Postgres in
docker — not here. SQLite test mode only verifies application-layer behavior.
"""
from __future__ import annotations

import re


def _uname(email: str) -> str:
    """Valid, per-email-unique username for the required signup field."""
    raw = re.sub(r"[^a-z0-9]", "", email.lower())
    raw = re.sub(r"^[0-9]+", "", raw) or "u"
    if len(raw) < 3:
        raw = f"{raw}usr"
    return raw[:30]


async def signup_vibe(client, email: str = "vc@acme.corp", display_name: str = "VC Tester"):
    resp = await client.post(
        "/api/vibe-coder/signup",
        json={
            "username": _uname(email),
            "email": email,
            "password": "password123",
            "display_name": display_name,
            "github_handle": "vctester",
            "bio": "vc test bio",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["access_token"]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def test_vibe_signup_returns_token(client):
    token = await signup_vibe(client, "first-vc@acme.corp")
    me = await client.get("/api/vibe-coder/me", headers=_auth(token))
    assert me.status_code == 200
    data = me.json()
    assert data["display_name"] == "VC Tester"
    assert data["project_count"] == 0


async def test_vibe_signup_duplicate_email(client):
    await signup_vibe(client, "dup-vc@acme.corp")
    resp = await client.post(
        "/api/vibe-coder/signup",
        json={
            "username": "othervcdup",
            "email": "dup-vc@acme.corp",
            "password": "password123",
            "display_name": "Other VC",
        },
    )
    assert resp.status_code == 409


async def test_project_three_cap(client):
    token = await signup_vibe(client, "cap-vc@acme.corp", "Cap VC")
    for i in range(3):
        r = await client.post(
            "/api/vibe-coder/projects",
            headers=_auth(token),
            json={"name": f"Project {i + 1}", "description": "desc"},
        )
        assert r.status_code == 201, r.text
        assert r.json()["sequence_no"] == i + 1
    # 4th must be rejected
    r = await client.post(
        "/api/vibe-coder/projects",
        headers=_auth(token),
        json={"name": "Project 4", "description": "desc"},
    )
    assert r.status_code == 409
    assert "3 projects" in r.json()["detail"]


async def test_project_patch_rejects_name(client):
    """The PATCH schema doesn't include `name` — providing it is silently
    ignored by Pydantic v2 (extra='ignore' default). The name field remains
    unchanged regardless of what the client sends.
    """
    token = await signup_vibe(client, "patch-vc@acme.corp", "Patch VC")
    r = await client.post(
        "/api/vibe-coder/projects",
        headers=_auth(token),
        json={"name": "Original", "description": "first"},
    )
    project_id = r.json()["id"]

    # Attempt to change name via patch — Pydantic drops the unknown field; name stays.
    r = await client.patch(
        f"/api/vibe-coder/projects/{project_id}",
        headers=_auth(token),
        json={"name": "Renamed", "description": "updated"},
    )
    assert r.status_code == 200
    assert r.json()["name"] == "Original"
    assert r.json()["description"] == "updated"


async def test_submit_requires_pan_and_github(client):
    token = await signup_vibe(client, "submit-vc@acme.corp", "Submit VC")
    r = await client.post(
        "/api/vibe-coder/projects",
        headers=_auth(token),
        json={"name": "Demo", "description": "x"},
    )
    project_id = r.json()["id"]
    r = await client.post(
        f"/api/vibe-coder/projects/{project_id}/submit", headers=_auth(token)
    )
    assert r.status_code == 403
    assert "PAN" in r.json()["detail"]


async def test_hide_transitions_state(client):
    token = await signup_vibe(client, "hide-vc@acme.corp", "Hide VC")
    r = await client.post(
        "/api/vibe-coder/projects",
        headers=_auth(token),
        json={"name": "Demo", "description": "x"},
    )
    project_id = r.json()["id"]
    r = await client.post(
        f"/api/vibe-coder/projects/{project_id}/hide", headers=_auth(token)
    )
    assert r.status_code == 200
    assert r.json()["state"] == "HIDDEN"

    r = await client.get(f"/api/vibe-coder/projects/{project_id}", headers=_auth(token))
    assert r.json()["state"] == "HIDDEN"


async def test_public_feed_excludes_drafts(client):
    token = await signup_vibe(client, "feed-vc@acme.corp", "Feed VC")
    await client.post(
        "/api/vibe-coder/projects",
        headers=_auth(token),
        json={"name": "Draft Project", "description": "x"},
    )
    r = await client.get("/api/vibe-coder/feed")
    assert r.status_code == 200
    names = [p["name"] for p in r.json()]
    assert "Draft Project" not in names
