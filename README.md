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
- `mongo` on `localhost:27017`
- `postgres` (pgvector image) on `localhost:5432`
- `redis` on `localhost:6379`

The API container mounts the local `backend/` directory and runs Uvicorn with
`--reload`, so backend edits are picked up during local development.

## Run locally

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
uvicorn app.main:app --reload
```
