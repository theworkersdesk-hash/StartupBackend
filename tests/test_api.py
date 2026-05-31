"""V5 API smoke tests."""
from __future__ import annotations

import re


def _uname(email: str) -> str:
    """Derive a valid, per-email-unique username (^[a-z][a-z0-9_]{2,29}$).

    `username` is a required, unique signup field; deriving it from the full
    email keeps each test account's handle distinct within the shared session
    DB."""
    raw = re.sub(r"[^a-z0-9]", "", email.lower())
    raw = re.sub(r"^[0-9]+", "", raw) or "u"
    if len(raw) < 3:
        raw = f"{raw}usr"
    return raw[:30]


# ---- helpers ------------------------------------------------------------

async def signup_founder(client, email: str = "test@acme.corp") -> str:
    resp = await client.post(
        "/api/auth/signup/founder",
        json={
            "username": _uname(email),
            "email": email,
            "password": "password123",
            "full_name": "Test Founder",
            "accepts_personal_email_with_digilocker": False,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["access_token"]


async def signup_investor(client, email: str = "investor@vc.com") -> str:
    resp = await client.post(
        "/api/auth/signup/investor",
        json={
            "username": _uname(email),
            "email": email,
            "password": "password123",
            "full_name": "Test Investor",
            "display_name": "Test VC",
            "linkedin_url": "https://linkedin.com/in/testvc",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["access_token"]


# ---- tests --------------------------------------------------------------

async def test_healthcheck(client):
    resp = await client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


async def test_founder_signup_rejects_free_email(client):
    resp = await client.post(
        "/api/auth/signup/founder",
        json={
            "username": "freeemailuser",
            "email": "user@gmail.com",
            "password": "password123",
            "full_name": "Test User",
            "accepts_personal_email_with_digilocker": False,
        },
    )
    assert resp.status_code == 422


async def test_founder_signup_free_email_with_digilocker_accepted(client):
    resp = await client.post(
        "/api/auth/signup/founder",
        json={
            "username": "solofounder",
            "email": "person@gmail.com",
            "password": "password123",
            "full_name": "Solo Founder",
            "accepts_personal_email_with_digilocker": True,
        },
    )
    assert resp.status_code == 201
    data = resp.json()
    assert "access_token" in data
    assert data["role"] == "FOUNDER"
    assert data["state"] == "PENDING_EMAIL"


async def test_founder_signup_duplicate_email(client):
    await signup_founder(client, "unique@corp.io")
    resp = await client.post(
        "/api/auth/signup/founder",
        json={
            "username": "dupfounder",
            "email": "unique@corp.io",
            "password": "password123",
            "full_name": "Dup",
            "accepts_personal_email_with_digilocker": False,
        },
    )
    assert resp.status_code == 409


async def test_login_success(client):
    await signup_founder(client, "login@startupco.in")
    resp = await client.post(
        "/api/auth/login",
        json={"email": "login@startupco.in", "password": "password123"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert "access_token" in data
    assert data["role"] == "FOUNDER"


async def test_login_wrong_password(client):
    await signup_founder(client, "wrongpw@startupco.in")
    resp = await client.post(
        "/api/auth/login",
        json={"email": "wrongpw@startupco.in", "password": "bad"},
    )
    assert resp.status_code == 401


async def test_investor_signup(client):
    resp = await client.post(
        "/api/auth/signup/investor",
        json={
            "username": "vcpartner",
            "email": "vc@fund.com",
            "password": "password123",
            "full_name": "VC Partner",
            "display_name": "VC Fund",
            "linkedin_url": "https://linkedin.com/in/vcpartner",
        },
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["role"] == "INVESTOR"
    assert data["state"] == "PENDING_ADMIN_APPROVAL"


async def test_public_feed_empty_on_fresh_db(client):
    resp = await client.get("/api/feed")
    assert resp.status_code == 200
    results = resp.json()
    assert isinstance(results, list)


async def test_feed_contains_no_pii_fields(client):
    resp = await client.get("/api/feed")
    assert resp.status_code == 200
    for item in resp.json():
        assert "founder_email" not in item
        assert "email" not in item
        assert "score" not in item


async def test_dsr_export_requires_auth(client):
    resp = await client.get("/api/dsr/export")
    assert resp.status_code == 401


async def test_dsr_export_returns_snapshot(client):
    token = await signup_investor(client, "dsr@fund.io")
    resp = await client.get(
        "/api/dsr/export",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    data = resp.json()
    # New DSR export is a structured snapshot (DPDP §5 / Hardening Rule 4).
    assert "request_id" in data
    assert "exported_at" in data
    assert data["user"]["role"] == "INVESTOR"
    # Email is present in the user's own export (it's their data) but never
    # in any other surface.
    assert "email" in data["user"]


async def test_dsr_delete_marks_scheduled(client):
    token = await signup_investor(client, "delete-me@fund.io")
    resp = await client.delete(
        "/api/dsr/delete",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "scheduled"
    assert "effective_by" in data


async def test_interest_requires_active_investor(client):
    token = await signup_investor(client, "pending@vc.io")
    import uuid
    resp = await client.post(
        "/api/connections/interested",
        json={"startup_id": str(uuid.uuid4()), "message": "x" * 50},
        headers={"Authorization": f"Bearer {token}"},
    )
    # Investor is PENDING_ADMIN_APPROVAL, not ACTIVE
    assert resp.status_code == 403


def test_interest_schema_rejects_short_message():
    import uuid
    import pytest
    from pydantic import ValidationError
    from app.schemas import InterestRequest

    with pytest.raises(ValidationError):
        InterestRequest(startup_id=uuid.uuid4(), message="short")


def test_interest_schema_accepts_valid_message():
    import uuid
    from app.schemas import InterestRequest

    req = InterestRequest(startup_id=uuid.uuid4(), message="x" * 50)
    assert len(req.message) == 50


# ---- V5 bucket / consent / grievance smoke tests ------------------------


async def test_bucket_options_lists_24(client):
    resp = await client.get("/api/startups/bucket-options")
    assert resp.status_code == 200
    data = resp.json()
    assert isinstance(data["buckets"], list)
    assert len(data["buckets"]) == 24
    assert "FINTECH" in data["buckets"]
    assert "OTHER" in data["buckets"]


async def test_consent_requires_auth(client):
    resp = await client.post(
        "/api/consent",
        json={"purpose": "terms_of_service", "granted": True},
    )
    assert resp.status_code == 401


async def test_consent_set_and_read(client):
    token = await signup_investor(client, "consent@vc.io")
    headers = {"Authorization": f"Bearer {token}"}
    set_resp = await client.post(
        "/api/consent",
        json={"purpose": "terms_of_service", "granted": True, "version": "2026-05"},
        headers=headers,
    )
    assert set_resp.status_code == 201
    assert set_resp.json()["granted"] is True

    read_resp = await client.get("/api/consent/mine", headers=headers)
    assert read_resp.status_code == 200
    purposes = {c["purpose"] for c in read_resp.json()["consents"]}
    assert "terms_of_service" in purposes


async def test_grievance_requires_auth(client):
    resp = await client.post(
        "/api/dsr/grievance",
        json={"category": "data-access", "summary": "A grievance summary text"},
    )
    assert resp.status_code == 401


async def test_grievance_filed_returns_sla(client):
    token = await signup_investor(client, "grievance@vc.io")
    resp = await client.post(
        "/api/dsr/grievance",
        json={"category": "data-access", "summary": "Need my data export sooner"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["ack_within_hours"] == 24
    assert data["resolution_sla_days"] == 15


def test_grievance_schema_rejects_short_summary():
    import pytest
    from pydantic import ValidationError
    from app.schemas import GrievanceRequest

    with pytest.raises(ValidationError):
        GrievanceRequest(category="x", summary="too short")


def test_takedown_schema_validates_target_type():
    import pytest
    import uuid
    from pydantic import ValidationError
    from app.schemas import TakedownRequest

    with pytest.raises(ValidationError):
        TakedownRequest(target_type="banana", target_id=uuid.uuid4(), reason="some reason text here")

    ok = TakedownRequest(
        target_type="startup", target_id=uuid.uuid4(), reason="describes the violation in detail"
    )
    assert ok.target_type == "startup"


def test_buckets_normalize_aliases():
    from app.lib.buckets import normalize_bucket

    assert normalize_bucket("fintech") == "FINTECH"
    assert normalize_bucket("totally-unknown-bucket-name") == "OTHER"


def test_prefilter_text_quality_flags_short():
    from app.services.prefilter import check_text_quality

    decision = check_text_quality(
        name="Co", description="", problem=None, solution=None
    )
    assert not decision.pass_
    assert "description_below_min" in decision.reasons


def test_prefilter_text_quality_flags_injection_tokens():
    from app.services.prefilter import check_text_quality

    body = "lorem ipsum " * 30
    decision = check_text_quality(
        name="Real Co", description=body, problem=None, solution=None
    )
    assert not decision.pass_
    assert any(r.startswith("banned_token:") for r in decision.reasons)


def test_reputation_rate_math():
    from app.services.reputation import _rate
    from decimal import Decimal

    assert _rate(0, 0) is None
    assert _rate(1, 4) == Decimal("0.2500")
    assert _rate(3, 3) == Decimal("1.0000")


def test_email_reverify_next_due():
    from datetime import datetime, timedelta, timezone
    from app.services.email_reverify import next_due_after, REVERIFY_INTERVAL_DAYS

    now = datetime(2026, 5, 11, tzinfo=timezone.utc)
    assert next_due_after(now) == now + timedelta(days=REVERIFY_INTERVAL_DAYS)
