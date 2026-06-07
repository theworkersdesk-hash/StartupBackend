# Backend — Undiscovered API (CLAUDE.md)

Python 3.12 FastAPI service for the **Undiscovered** platform. Runs in its
own Docker stack alongside MongoDB; Postgres (pgvector) and Redis live in
their own stacks (`../postgres/`, `../redis/`). Workers are separate
processes under `../workers/` and share this codebase's models and the
budget allocator.

> Repo-root `../CLAUDE.md` is the canonical source of project rules.
> This file covers backend-specific structure and conventions. The 8
> Hardening Rules in the root file always win on conflict.

---

## 1. What this service does

The API is the system of record for everything *transactional* on
Undiscovered:

- Founder, investor, vibe-coder, and admin accounts; sessions; password
  reset; email OTP challenges.
- Founder identity verification (KYC) and the `rate_limit_hash` ledger.
- The **5-step V5 founder signup**, including the LLM bucket-classification
  step.
- Submission lifecycle for the Proof-of-Innovation pipeline (state machine,
  presigned R2 uploads, status polling, publish-or-hide gate, appeal).
- Public feed + public startup profiles (anonymous — **no founder PII**).
- Investor "Interested" requests — V5 direct-email relay, rate-limited
  3/day with a 30-day same-startup cooldown.
- Vibe-coder lane (named-on-feed, GitHub-OAuth + PAN-gated).
- Admin queues (KYC review, low-confidence bucket review, investor
  approval).
- DPDP DSR export + deletion endpoints; grievance intake.

Anything that needs an LLM (bucket classification, sub-agents, judge,
appeals) goes through `app/middleware/budget_allocator.py`. Routers and
services never call provider SDKs directly.

---

## 2. Stack

- **Python 3.12** async throughout. Type hints everywhere; aim for
  `mypy --strict` on new modules.
- **FastAPI** for HTTP. **Pydantic v2** for I/O.
- **SQLAlchemy 2.0 async** for Postgres. **Alembic** for migrations.
- **Motor** for MongoDB (rubric outputs, agent logs, feed read-cache).
- **redis.asyncio** for Redis (sessions, rate-limiter counters, OTP
  challenges, cache-aside).
- **pgvector** for the 24h semantic web-search cache.
- **passlib[bcrypt]** for password hashing; **python-jose** for JWT.
- **aiosmtplib** for SMTP delivery (with a /tmp outbox fallback when
  `SMTP_ENABLED=false`).
- **arq** is available for queue work but the in-process scheduler
  (`app/services/scheduler.py`) drives Phase-1 crons.

---

## 3. Folder layout (current)

```
backend/
├── Dockerfile
├── docker-compose.yml          # api + mongo (postgres/redis are external stacks)
├── pyproject.toml
├── pytest.ini
├── alembic.ini
├── alembic/
│   └── versions/
│       ├── 0001_v5_initial.py
│       ├── 0002_v5_bucket_constraint.py
│       ├── 0003_web_search_cache.py
│       ├── 0004_telemetry_consent.py
│       ├── 0005_vibe_coder.py
│       ├── 0006_user_username.py
│       ├── 0007_password_reset_tokens.py
│       ├── 0008_email_otp_challenges.py
│       └── 0009_hot_path_indexes.py   # partial indexes for scheduler crons
├── app/
│   ├── main.py                 # FastAPI factory + lifespan
│   ├── config.py               # Settings (env-driven)
│   ├── database.py             # Async engine + get_db + session_maker
│   ├── dependencies.py         # current_user, role guards, rate-limit deps
│   ├── auth_utils.py           # JWT, cookies, password hashing
│   ├── models.py               # SQLAlchemy 2.0 models (V5 schema)
│   ├── schemas.py              # Pydantic v2 request/response schemas
│   ├── lib/
│   │   ├── buckets.py          # 23-bucket taxonomy + helpers
│   │   └── crypto.py           # pgcrypto helpers for encrypted PII columns
│   ├── middleware/
│   │   └── budget_allocator.py # MUST wrap every LLM call; writes cost_ledger
│   ├── services/
│   │   ├── bucket_classifier.py
│   │   ├── connection_lifecycle.py
│   │   ├── email_relay.py        # V5 investor → founder direct email
│   │   ├── email_reverify.py     # 90-day re-verification cron job
│   │   ├── feed_cache.py
│   │   ├── mongo_repo.py
│   │   ├── prefilter.py          # cheap pre-filter gate (Rule 5)
│   │   ├── r2_upload.py
│   │   ├── redis_cache.py        # read-through cache (allow-list)
│   │   ├── reputation.py
│   │   ├── retention.py          # R2 lifecycle + legal_hold_flag
│   │   ├── scheduler.py          # in-process async cron loop
│   │   ├── telemetry.py
│   │   ├── vibe_coder.py
│   │   └── web_search_cache.py   # pgvector 24h TTL
│   └── routers/
│       ├── admin.py
│       ├── auth.py             # signup/login/logout for all roles
│       ├── connections.py      # V5 direct-email relay
│       ├── consent.py          # explicit DPDP consent records
│       ├── dsr.py              # /api/dsr/export, /api/dsr/delete
│       ├── feed.py             # public feed + tier filtering
│       ├── founder.py          # founder dashboard, inbox
│       ├── health.py
│       ├── identity.py         # KYC + OTP confirm
│       ├── investor.py         # investor profile + history
│       ├── startups.py         # public startup profile (SSR target)
│       ├── submissions.py      # POI upload, status, publish, appeal
│       └── vibe_coder.py
└── tests/
    ├── conftest.py
    ├── test_api.py
    └── test_vibe_coder.py
```

---

## 4. Database conventions

- **Migrations are the source of truth.** Never edit `app/models.py` without
  a paired Alembic migration in `alembic/versions/`.
- **Naming.** Files are zero-padded incrementing IDs:
  `0010_<snake_case_topic>.py`. The `revision` and `down_revision` columns
  must form a single linear chain — no branching.
- **Encrypted PII columns** use the helpers in `app/lib/crypto.py`. Touch
  the ciphertext, never the plaintext, in queries.
- **Partial indexes** for hot scheduler queries live in
  `0009_hot_path_indexes.py`. Mirror that pattern for new cron workloads:
  predicate-matched, `CREATE INDEX IF NOT EXISTS`, and a comment naming the
  query that uses it.
- **Append-only ledgers** — never `UPDATE` or `DELETE` rows in
  `submission_ledger` or `cost_ledger`. New states write a new row.
- **SQLAlchemy 2.0 style only.** `select(Submission).where(...)` — no
  `Query`, no implicit autoflush. All session work is async.

### Postgres tables this service owns

`users`, `founder_identity`, `submissions`, `submission_ledger`,
`connection_requests`, `cost_ledger`, `retention_policy`,
`user_email_state`, `web_search_cache`, `admin_review_queue`,
`startups`, `email_otp_challenges`, `password_reset_tokens`,
`telemetry_consent`, `vibe_coder_profiles`, `vibe_coder_projects`.

### MongoDB collections

`scoring_runs`, `tier_decisions`, `feed_cache`. Indexes are created on
boot by `app.services.mongo_repo.ensure_indexes`.

### Redis allow-list

See `app/services/redis_cache.py` — the docstring is authoritative. Do
not cache auth flows, write paths, ledgers, or PII-bearing dashboards.

---

## 5. LLM cost governance (Rule 5)

Every LLM call goes through `BudgetAllocator`. Direct provider SDK use in
a router or service is a PR-blocking violation.

```python
from decimal import Decimal
from app.middleware.budget_allocator import BudgetAllocator

async with BudgetAllocator(
    session,
    submission_id=submission_id,
    max_usd=Decimal("0.50"),
) as alloc:
    out = await alloc.call(
        model="claude-haiku-4-5",
        prompt=prompt,
        stage="bucket_classifier",
        client=anthropic_client,
    )
```

Rules of engagement:
- **Estimate before; record after.** The allocator estimates cost from the
  prompt size and the per-million-token table in `MODEL_PRICES`, hard-fails
  if cumulative spend would exceed `max_usd`, then writes the actual
  tokens + USD to `cost_ledger` after the call. The post-call row is
  written even on `BudgetExceeded` so the audit trail is complete.
- **Tiered model selection.** Sub-agents use the cheap tier (Haiku /
  Gemini Flash); judge uses the strong tier (Sonnet / Gemini Pro).
- **Token budgets per submission:** ingestion 5 k / orchestrator 10 k /
  4 sub-agents × 30 k = 120 k / judge 10 k ≈ 145 k total.
- **Web search:** 20 calls max per submission; route through
  `web_search_cache.py` (pgvector, 24 h TTL, ≥ 40 % target hit rate).

---

## 6. Auth + sessions

- Backend issues a JWT signed with `JWT_SECRET` (HS256, 7-day expiry by
  default). Issued as an **http-only cookie** (`access_token`) plus a
  readable non-secret `ud_authed` hint cookie; `get_current_user` accepts
  the `Authorization: Bearer` header **or** the cookie. `set_auth_cookies` /
  `clear_auth_cookies` live in `auth_utils.py`. Login / OTP-send /
  forgot-password are rate-limited (fail-open) via
  `redis_cache.rate_limit_hit`.
- `app/dependencies.py` exposes `current_user`, `current_founder`,
  `current_investor`, `current_admin`. Use the role-specific helpers — they
  401/403 correctly.
- **Never** put auth tokens in `localStorage` on the frontend or echo them
  back to the client outside the cookie.
- WhatsApp OTP is mandatory for founders (Rule 8). Email OTP challenges
  live in `email_otp_challenges`; reset tokens in `password_reset_tokens`.

---

## 7. Schedulers + workers

`app/services/scheduler.py` is an in-process async cron loop. Jobs are
`async def (session: AsyncSession) -> None`; the loop opens a session per
tick, runs the job, commits, sleeps.

When the API is scaled horizontally, set `SCHEDULER_ENABLED=false` on the
replicas and run **exactly one** dedicated worker: `python -m
workers.scheduler.main` (see `../workers/CLAUDE.md`). The job functions
are reused verbatim — same `register_default_jobs()`, different host.

Current default jobs (registered in `register_default_jobs`):
- Email re-verification sweep (`email_reverify`).
- Retention expiry sweep (`retention`).
- Connection-request cooldown expiry.
- Cost ledger daily rollup (when telemetry lands).

---

## 8. Running

### Docker (recommended)

```bash
docker network create undiscovered-net    # once
(cd ../postgres && docker compose up -d)
(cd ../redis    && docker compose up -d)
cd backend
docker compose up --build                 # api on :8001, mongo on :27019 (host)
```

The api container mounts `.` into `/app` and runs uvicorn with `--reload`.
Live edits in `app/` reload without a rebuild.

### Local (no docker)

```bash
python -m venv venv && . venv/bin/activate
pip install -e .[dev]
alembic upgrade head
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

Set in `.env`: `DATABASE_URL`, `MONGO_URL`, `REDIS_URL`, `JWT_SECRET`,
`HASH_PEPPER`, `PII_ENCRYPTION_KEY`. See `app/config.py` for the full list.

### Quality gates

```bash
pytest                       # unit + integration tests
alembic upgrade head         # apply pending migrations
ruff check .                 # lint
black --check .              # formatting
```

---

## 9. Conventions

- **Async only.** No `time.sleep`, no sync DB calls. Use `asyncio.sleep`
  and `AsyncSession` everywhere.
- **Pydantic v2.** All request bodies and response shapes are Pydantic
  models — do not return raw `dict`s.
- **Errors are HTTPExceptions.** Keep the shape `{ "detail": "..." }`; the
  frontend `getErrorMessage` helper depends on it.
- **CORS in `main.py`** is an explicit allow-list from `CORS_ALLOW_ORIGINS`
  (never `*` with credentials). `config.py` refuses to boot in production on
  a wildcard or on the shipped default `JWT_SECRET` / `HASH_PEPPER` /
  `PII_ENCRYPTION_KEY`.
- **Lifespan handlers** in `main.py` start the scheduler, ensure Mongo
  indexes, and close the Redis pool. Add new resource setup/teardown there.
- **No business logic in routers.** Routers do auth + validation +
  dispatch. The work lives in `app/services/*`.

---

## 10. What this service must NOT do

- **Never** display a 0–100 aggregate score (Rule 2).
- **Never** return a founder's email in any public or investor-facing API
  response. The only place a founder's email surfaces is in their own
  authenticated dashboard.
- **Never** call an LLM provider SDK from a router/service — go through
  `BudgetAllocator`.
- **Never** pass raw user-submitted text to the judge. The pipeline (Rule 7)
  is fixed; the structured-extraction output is what the judge sees.
- **Never** mutate `submission_ledger` or `cost_ledger` rows.
- **Never** drop or rename a column on a production-used table without a
  multi-step migration plan.
- **Never** cache auth flows, write paths, or PII-bearing dashboards in
  Redis. The allow-list in `redis_cache.py` is exhaustive.

---

## 11. When in doubt

If a ticket conflicts with founder anonymity, the 0–100-score ban,
publish-or-hide, the budget allocator, or the direct-email relay
constraints — **stop and ask.** These are load-bearing. Read the matching
section in `../CLAUDE.md` or in `../files/PLAN_V5.md` before deciding.
