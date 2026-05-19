from __future__ import annotations

import os

os.environ["APP_ENV"] = "test"
# Use SQLite for unit tests (no PostgreSQL dialect features in these tests)
os.environ["POSTGRES_URL"] = "sqlite+aiosqlite:///./test_suite.db"
os.environ["MONGO_URL"] = "mongodb://localhost:27017/undiscovered_test"
os.environ["REDIS_URL"] = "redis://localhost:6379/1"
os.environ["HASH_PEPPER"] = "test-pepper"
os.environ["PII_ENCRYPTION_KEY"] = "test-pii-key"
# Tests don't want background asyncio loops poking the DB while assertions run.
os.environ["SCHEDULER_ENABLED"] = "false"

from pathlib import Path

import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.database import init_models
from app.main import app


@pytest_asyncio.fixture(scope="session", autouse=True)
async def prepare_database():
    db_path = Path("test_suite.db")
    if db_path.exists():
        db_path.unlink()

    await init_models()
    yield

    if db_path.exists():
        db_path.unlink()


@pytest_asyncio.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c
