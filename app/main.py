import asyncio
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response

from app.config import settings
from app.database import get_db
from app.services.scheduler import register_default_jobs, scheduler
from app.routers.health import router as health_router
from app.routers.auth import router as auth_router
from app.routers.identity import router as identity_router
from app.routers.submissions import router as submissions_router
from app.routers.feed import router as feed_router
from app.routers.connections import router as connections_router
from app.routers.dsr import router as dsr_router
from app.routers.admin import router as admin_router
from app.routers.startups import router as startups_router
from app.routers.founder import router as founder_router
from app.routers.investor import router as investor_router
from app.routers.consent import router as consent_router
from app.routers.vibe_coder import router as vibe_coder_router
from app.routers.support import router as support_router, admin_router as support_admin_router
from app.routers.payments import router as payments_router


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Best-effort: Mongo / scheduler / cache warmup. Don't crash boot if any fails.
    try:
        from app.services.mongo_repo import ensure_indexes as ensure_mongo_indexes
        await ensure_mongo_indexes()
    except Exception:  # noqa: BLE001
        pass
    if settings.SCHEDULER_ENABLED:
        register_default_jobs()
        await scheduler.start()
    try:
        yield
    finally:
        if settings.SCHEDULER_ENABLED:
            await scheduler.stop()
        # Cleanly close the Redis connection pool so reload cycles don't leak.
        try:
            from app.services import redis_cache as _redis_cache
            await _redis_cache.close()
        except Exception:  # noqa: BLE001
            pass


# Hide interactive docs + OpenAPI schema in production (info-disclosure surface).
_docs_url = None if settings.is_production else "/docs"
_redoc_url = None if settings.is_production else "/redoc"
_openapi_url = None if settings.is_production else "/openapi.json"

app = FastAPI(
    title="Undiscovered API",
    version="0.1.0",
    description="Phase 1 backend foundation for the Undiscovered startup platform.",
    lifespan=lifespan,
    docs_url=_docs_url,
    redoc_url=_redoc_url,
    openapi_url=_openapi_url,
)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Defence-in-depth response headers. The API is JSON-only, so a tight
    CSP that forbids scripts is safe and blocks any reflected-content abuse."""

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'none'; frame-ancestors 'none'; base-uri 'none'",
        )
        if settings.is_production:
            response.headers.setdefault(
                "Strict-Transport-Security",
                "max-age=63072000; includeSubDomains; preload",
            )
        return response


# Hold references to in-flight log writes so the event loop doesn't GC them
# mid-flight (asyncio only keeps weak refs to tasks).
_log_tasks: set[asyncio.Task] = set()


class RequestLogMiddleware(BaseHTTPMiddleware):
    """Persist every API request + response to MongoDB `request_logs`.

    Credentials/PII are redacted in the log service. The DB write is
    fire-and-forget so it never adds latency or fails the request, and
    streaming/SSE responses are passed through untouched.
    """

    async def dispatch(self, request: Request, call_next):
        from app.services import request_log

        if not request_log.should_log(request.url.path):
            return await call_next(request)

        start = time.perf_counter()
        req_body = await request.body()  # cached on request; handlers re-read it
        req_headers = dict(request.headers)
        req_cookies = dict(request.cookies)
        req_ctype = request.headers.get("content-type", "")

        response = await call_next(request)

        # Don't buffer streaming responses (e.g. SSE) — pass them straight back.
        resp_ctype = response.headers.get("content-type", "")
        if resp_ctype.startswith("text/event-stream"):
            return response

        chunks = [chunk async for chunk in response.body_iterator]
        resp_body = b"".join(chunks)
        duration_ms = (time.perf_counter() - start) * 1000

        try:
            doc = request_log.build_doc(
                method=request.method,
                path=request.url.path,
                query=request.url.query,
                request_headers=req_headers,
                request_cookies=req_cookies,
                request_body=req_body,
                request_content_type=req_ctype,
                status_code=response.status_code,
                response_headers=dict(response.headers),
                response_body=resp_body,
                response_content_type=resp_ctype,
                client_ip=request.client.host if request.client else "unknown",
                duration_ms=duration_ms,
            )
            task = asyncio.create_task(request_log.write_log(doc))
            _log_tasks.add(task)
            task.add_done_callback(_log_tasks.discard)
        except Exception:  # noqa: BLE001 — logging must never break the response
            pass

        # Rebuild the response since we consumed its body iterator.
        return Response(
            content=resp_body,
            status_code=response.status_code,
            headers=dict(response.headers),
            media_type=response.media_type,
        )


app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(RequestLogMiddleware)

# CORS — explicit allow-list (never "*" with credentials). Configured via
# CORS_ALLOW_ORIGINS; the production guard in config.py rejects a wildcard.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)

app.include_router(health_router)
app.include_router(auth_router, prefix="/api")
app.include_router(identity_router, prefix="/api")
app.include_router(submissions_router, prefix="/api")
app.include_router(feed_router, prefix="/api")
app.include_router(connections_router, prefix="/api")
app.include_router(dsr_router, prefix="/api")
app.include_router(admin_router, prefix="/api")
app.include_router(startups_router, prefix="/api")
app.include_router(founder_router, prefix="/api")
app.include_router(investor_router, prefix="/api")
app.include_router(consent_router, prefix="/api")
app.include_router(vibe_coder_router, prefix="/api")
app.include_router(support_router, prefix="/api")
app.include_router(support_admin_router, prefix="/api")
app.include_router(payments_router, prefix="/api")

@app.get("/", tags=["meta"])
async def root() -> dict[str, str]:
    return {
        "name": "Undiscovered API",
        "status": "ok",
        "environment": settings.app_env,
        "docs": "/docs",
    }
