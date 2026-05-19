# Backend — Undiscovered API

Python FastAPI service for the **Undiscovered** platform. Runs in its own Docker
stack alongside Postgres (pgvector), MongoDB, and Redis. Workers and the AI
scoring pipeline are separate processes (see `/workers` at the repo root) but
share this codebase's models and the same Postgres/Mongo instances.

> **Repo-root `CLAUDE.md` is the canonical source of project rules.** This file
> covers backend-specific structure and conventions. The 8 Hardening Rules and
> the cross-cutting "do / don't" lists in the root file always win on conflict.

---

## 1. What this service does

The API is the system of record for everything *transactional* on Undiscovered:

- Founder + investor accounts and sessions.
- Founder identity verification (KYC) and the `rate_limit_hash` ledger.
- Startup creation during the **5-step V5 signup flow**, including the LLM
  bucket-classification step.
- Submission lifecycle for the Proof-of-Innovation pipeline (state machine,
  presigned R2 uploads, status polling, publish-or-hide gate, appeal).
- Public feed + public startup profiles (anonymous; **no founder PII**).
- Investor "Interested" requests — direct-email relay, rate-limited per V5.
- Admin queues (KYC review, low-confidence bucket review, investor approvals).
- DPDP data-subject-rights export + deletion endpoints.

Anything that needs an LLM (bucket classification, sub-agents, judge) goes
through `app/middleware/budget_allocator.py`. Routers and services never call
LLM SDKs directly.

---

## 2. Stack

- **Python 3.12**, async throughout. Type hints everywhere; `mypy --strict`.
- **FastAPI** for HTTP. **Pydantic v2** for I/O.
- **SQLAlchemy 2.0** async style for Postgres. **Alembic** for migrations.
- **Motor** for MongoDB (rubric outputs, agent logs, feed read-cache).
- **Redis** (sessions, rate-limiter counters, job-progress tokens).
- **pgvector** Postgres extension for the 24h semantic web-search cache.
- **Black + Ruff** for formatting/linting; **pytest** for tests.

---

## 3. Folder layout

```
backend/
├── Dockerfile
├── docker-compose.yml          # api + mongo + postgres(pgvector) + redis
├── pyproject.toml
├── alembic.ini
├── alembic/
│   └── versions/
│       └── 0001_v5_initial.py  # V5 schema baseline
├── app/
│   ├── main.py                 # FastAPI factory; mounts all routers under /api
│   ├── config.py               # Settings (env-driven, Pydantic Settings)
│   ├── database.py             # Async engine + get_db dependency
│   ├── dependencies.py         # Auth, current_user, rate-limit deps
│   ├── auth_utils.py           # JWT / Clerk helpers
│   ├── models.py               # SQLAlchemy 2.0 models — V5 schema
│   ├── schemas.py              # Pydantic v2 request/response schemas
│   ├── lib/
│   │   └── crypto.py           # pgcrypto helpers for encrypted PII columns
│   ├── middleware/
│   │   └── budget_allocator.py # MUST wrap every LLM call; writes cost_ledger
│   ├── services/               # Business logic (one module per bounded context)
│   └── routers/
│       ├── health.py
│       ├── auth.py             # /api/auth/signup/founder, /api/auth/login
│       ├── identity.py         # KYC submit + OTP confirm
│       ├── submissions.py      # POI doc/video upload, status, publish, appeal
│       ├── feed.py             # Public feed + startup profile
│       ├── connections.py      # Investor "Interested" relay (V5 direct email)
│       ├── admin.py            # KYC queue, bucket review, investor approval
│       └── dsr.py              # DPDP export + delete
└── tests/
```

`app/main.py` mounts every router under `/api`, so the public surface is
`/api/v1/...` (versioning is enforced via the router prefix conventions, see
the repo-root CLAUDE.md §6 for the canonical endpoint list).

---

## 4. PLAN_V5 — what changed for the backend

V5 supersedes the V3/V4 product spec for three things. Everything else from V4
still applies (5-dimension rubric, 4-tier display, 3-run consensus, 90-day video
retention, prompt-injection defense, $0.50/submission cap).

### 4.1 Anonymous founders

- Founder name, email, and identity values are **encrypted at rest** (pgcrypto;
  see `app/lib/crypto.py`). Decryption only happens server-side inside the
  email relay and the admin dashboard endpoints.
- **No API response on the public or investor surface returns founder name,
  email, or identity.** Public startup profile returns only the
  `verified_founder` badge: `{ id_type, verified_at }`.
- The founder dashboard endpoints decrypt and return the founder's *own* PII —
  that is the only place outside admin where decryption happens.

### 4.2 5-step founder signup with bucket classification

The signup flow creates rows in this order:

1. **Step 1 — Account.** `POST /api/auth/signup/founder` — email + WhatsApp +
   password. Email goes through deliverability + work-domain check (Hardening
   Rule 8). Returns a partial-account session.
2. **Step 2 — Identity.** `POST /api/identity/verify` →
   `POST /api/identity/otp/confirm`. Writes `founder_identity` only after
   ownership-verified KYC (Hardening Rule 1). `rate_limit_hash` enforced.
3. **Step 3 — Startup details.** 8 fields (name, tagline, description, problem,
   solution, stage, website, founding_date). Stored in `startups` with state
   `DRAFT`.
4. **Step 4 — Bucket classify.** Synchronous LLM call (~5–15s, hard cap $0.01).
   Writes `bucket_classification_log` and updates `startups.primary_bucket /
   secondary_buckets / bucket_confidence`. Confidence < 0.5 → enqueue admin
   review. Failure → default `OTHER` + admin review.
5. **Step 5 — Confirm/override.** Founder may override the bucket from the
   23-bucket dropdown. Override sets `bucket_overridden_by_user = true`. State
   moves to `PROFILE_COMPLETE`.

POI doc + video upload, scoring, and publish remain a **later, separate step**.
Only `PUBLISHED` startups appear in the feed.

### 4.3 Direct-email investor "Interested" relay

V4's double opt-in is **replaced** for V5. Each investor click sends an email
to the founder via SES/Resend, gated by:

- **3 clicks per investor per calendar day**, 21/week, 60/month.
- **One click per `(investor_id, startup_id)` per 30 days.**
- Required personal message **50–500 chars**.
- Investor account must be admin-approved + LinkedIn-OAuth verified.
- `connection_request` row created with state `EMAIL_SENT` regardless of
  founder action. Reply-tracking webhook flips state to `RESPONDED` when the
  founder's reply lands; otherwise `NO_RESPONSE` after 14 days.
- Email headers: `Reply-To: {investor_email}` (founder's reply goes straight to
  the investor — founder reveals their address only by replying),
  `X-Connection-Request-ID: {id}` (used for reply correlation).
- **Founder email is never returned in any API response.** Relay-only.

### 4.4 Updated state machines

- **Startup lifecycle:** `DRAFT → PROFILE_COMPLETE → SUBMISSION_QUEUED →
  SCORING → AWAITING_PUBLISH → {PUBLISHED, HIDDEN}`. Failures
  (`FAILED|TIMEOUT|REJECTED`) branch off `SCORING` and refund the identity try.
- **Submission state machine** (unchanged from V4): `QUEUED → VALIDATING →
  PROCESSING → SCORING → AWAITING_PUBLISH → COMPLETE`. Every transition writes
  to `submission_ledger`.
- **Connection request states** (V5): `EMAIL_SENT → {RESPONDED, NO_RESPONSE}`.
  V4's `PENDING / ACCEPTED / PASSED / EXPIRED` are removed — any code or
  endpoint that still references them is V4 residue and must be deleted as
  part of UND-102.

---

## 5. Data model — backend's view

### Postgres (system of record)

- `users`, `founder_identity`, `investor_profile`
- `startups` — V5 columns: `primary_bucket`, `secondary_buckets[]`,
  `bucket_confidence`, `bucket_overridden_by_user`, `state`
- `submissions`, `submission_ledger` *(append-only)*
- `connection_requests` — V5 states only
- `cost_ledger` *(append-only)*
- `retention_policy`, `user_email_state`, `admin_review_queue`
- `bucket_classification_log` — full request/response trace per signup

PII columns (`users.full_name`, `users.email_encrypted`,
`founder_identity.id_value`, `founder_identity.authorized_signatory_pan`) are
`LargeBinary`, written/read via pgcrypto helpers in `app/lib/crypto.py`.

### MongoDB

- `scoring_runs` — one doc per (submission_id, run_index ∈ {1,2,3})
- `tier_decisions` — derived modal tier + agreement
- `feed_cache` — denormalized read model

### Redis

- Sessions, sliding-window rate counters, SSE/job-progress tokens.

---

## 6. Conventions that aren't optional

- **Every LLM call goes through `BudgetAllocator`.** It enforces the
  per-submission $0.50 cap (and the $0.01 bucket-classification cap), records a
  `cost_ledger` row, and routes Haiku/Flash for sub-agents vs. Sonnet/Pro for
  the judge. Direct SDK use from a router or service is a review-blocking bug.
- **`submission_ledger` and `cost_ledger` are append-only.** No `UPDATE`, no
  `DELETE`. Schema migrations must not introduce mutating paths to them.
- **All schema changes go through Alembic.** Don't edit `app/models.py` without
  an accompanying migration in `alembic/versions/`.
- **Async all the way down.** No sync DB calls in request handlers. Use
  `AsyncSession` from `app/database.py`.
- **Pydantic v2 for every request and response.** No raw `dict` returns.
- **SQLAlchemy 2.0 style only.** No legacy `Query` API.
- **Parameterized SQL, always.** Never f-string a value into a query.
- **Never expose 0–100 aggregate scores.** Public surface is the 4 tiers
  (`EMERGING / NOTABLE / BREAKTHROUGH / FRONTIER`) plus the per-dimension 1–5
  rubric.
- **Never return founder name/email/identity** on a public or investor endpoint.
  Only the founder's own dashboard and admin endpoints decrypt PII.
- **`rate_limit_hash` is `sha256(id_type + id_value + verified_owner_pan)`.**
  Switching ID types must not bypass the 2-tries-per-90-days cap.

---

## 7. Running the service

### Docker (recommended)

From this directory:

```bash
docker compose up --build
```

Brings up:

- `api` on `http://localhost:8000` (Uvicorn `--reload`, `./` bind-mounted)
- `mongo` on `localhost:27017`
- `postgres` (`pgvector/pgvector:pg16`) on `localhost:5432`
- `redis` on `localhost:6379`

The compose file creates the shared external network `undiscovered-net` on
first run. The frontend stack joins it as `external: true`, so the web
container reaches this service at `http://api:8000` over docker DNS while the
browser uses `http://localhost:8000/api`.

### Local (no docker)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .[dev]
alembic upgrade head
uvicorn app.main:app --reload
```

You'll need Postgres (with pgvector), Mongo, and Redis running locally — point
the connection strings via env vars (see `app/config.py`).

### Tests

```bash
pytest
```

CI runs `python -m compileall app` and `pytest` on every push/PR
(`.github/workflows/ci.yml`).

---

## 8. When in doubt

For anything touching identity verification, rate limiting, LLM cost, prompt
injection, retention, or the investor↔founder contact flow — **stop and ask**.
These are the load-bearing parts of the design. Read the matching section in
the repo-root `CLAUDE.md` first; if PLAN_V5 changed it, that file is in
`files/PLAN_V5.md`.
