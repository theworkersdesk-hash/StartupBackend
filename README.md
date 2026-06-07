# Undiscovered API

Minimal FastAPI foundation for the Phase 1 platform.

## Run with Docker

From the repo root:

```bash
docker compose up --build
```

Make sure the Docker daemon/Desktop is running before starting the stack.

This starts:

- `web` on `http://localhost:3000`
- `api` on `http://localhost:8000`
- `mongo` on `localhost:27019`  (in-container port 27017)
- `postgres` (pgvector image) on `localhost:5432`
- `redis` on `localhost:6381`  (in-container port 6379)

The API container mounts the local `backend/` directory and runs Uvicorn with
`--reload`, so backend edits are picked up during local development.

## Run locally

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
uvicorn app.main:app --reload
```

## Tests

```bash
pytest -q          # SQLite-backed unit/integration suite
```

## Configuration (environment variables)

Secrets must be set in production — the app **refuses to boot** (`APP_ENV=production`)
on the shipped insecure defaults or on a wildcard CORS policy.

| Variable | Default (dev) | Purpose |
|----------|---------------|---------|
| `APP_ENV` | `development` | `production` enables the boot guards, HSTS, hides `/docs`, forces Secure cookies. |
| `JWT_SECRET` | dev placeholder | HS256 signing key. **Must override in prod.** |
| `HASH_PEPPER` | dev placeholder | Pepper for email/identity hashes. **Override in prod.** |
| `PII_ENCRYPTION_KEY` | dev placeholder | pgcrypto PII key + Fernet key for encrypted log bodies. **Override in prod.** |
| `CORS_ALLOW_ORIGINS` | localhost:3000/3001/3002 | Comma-separated allow-list. Never `*` with credentials. |
| `AUTH_COOKIE_NAME` | `access_token` | http-only session cookie name. |
| `AUTH_COOKIE_SAMESITE` | `lax` | Use `none` (with HTTPS) for cross-origin browser→API. |
| `TRUSTED_PROXY_CIDRS` | _(empty)_ | CIDRs whose `X-Forwarded-For` is trusted for rate-limit client IPs. Empty = trust none. |
| `REQUEST_LOG_ENABLED` | `true` | Toggle the Mongo request/response audit log. |
| `REQUEST_LOG_TTL_DAYS` | `90` | Auto-expire log docs; `0` = keep forever. |
| `REQUEST_LOG_MAX_BODY_BYTES` | `65536` | Per-body capture cap. |
| `DATABASE_URL` / `MONGO_URL` / `REDIS_URL` | local | Datastore DSNs. |

## Auth & security posture

- Login issues the JWT as an **http-only cookie** (`access_token`) plus a readable
  `ud_authed` hint cookie; `get_current_user` accepts the cookie **or** an
  `Authorization: Bearer` header. The token is never exposed to JS.
- Login / OTP-send / password-reset are **rate-limited** (Redis fixed-window,
  fail-open) keyed by client IP + account.
- Security headers (CSP, HSTS in prod, `X-Frame-Options`, `nosniff`,
  `Referrer-Policy`) are applied by middleware.
- KYC OTP is disabled in production until the real KYC integration lands (no
  fixed dev code can reach prod).

## Request audit log (MongoDB `request_logs`)

Middleware records every API request + response: `method`, `path`, `status_code`,
`user_id`, `client_ip`, `duration_ms`, `created_at`. Credentials
(Authorization/Cookie headers, `password`/`otp`/`token`/`pan` body fields) are
**redacted**; the remaining request/response bodies are **Fernet-encrypted at
rest** (`request.body_encrypted` / `response.body_encrypted`). Decrypt with
`app.lib.crypto.decrypt_text` + `json.loads`.

## Support tickets

Tickets are stored in MongoDB, **bucketed by user type**:
`support_tickets_founder`, `support_tickets_investor`, `support_tickets_vibe_coder`.
Each ticket records `user_id` + `user_info`, the form (`email`, `issue`,
`description` — all required), `status`, `admin_notes`, and timestamps. Each user
may hold at most **3 active** tickets (`OPEN`/`IN_PROGRESS`) at once.

| Method | Path | Who |
|--------|------|-----|
| `POST` | `/api/support/tickets` | user — create (cap-enforced) |
| `GET` | `/api/support/tickets` | user — own tickets |
| `GET` | `/api/support/tickets/limit` | user — active count / can-create |
| `GET` | `/api/admin/support/tickets?role=&status=&user_id=` | admin — list |
| `PATCH` | `/api/admin/support/tickets/{role}/{ticket_id}` | admin — status + note |
