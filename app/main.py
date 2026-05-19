from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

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


app = FastAPI(
    title="Undiscovered API",
    version="0.1.0",
    description="Phase 1 backend foundation for the Undiscovered startup platform.",
    lifespan=lifespan,
)

# CORS for local Next.js frontend
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"], # Should be tightened in production
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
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

@app.get("/", tags=["meta"])
async def root() -> dict[str, str]:
    return {
        "name": "Undiscovered API",
        "status": "ok",
        "environment": settings.app_env,
        "docs": "/docs",
    }
