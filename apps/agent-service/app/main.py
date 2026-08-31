"""SecurePipeline agent-service bootstrap.

Exposes liveness/readiness so the M1 infra gates are verifiable. The ADK
orchestration worker (M4) plugs into this same lifespan and Redis/DB handles.
"""
from __future__ import annotations

import os
from contextlib import asynccontextmanager

import redis
import uvicorn
from fastapi import FastAPI
from psycopg_pool import ConnectionPool
from pydantic import BaseModel

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://devsecops:devsecops_local@localhost:5432/devsecops_db",
)
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")

_db: ConnectionPool | None = None
_redis_client: redis.Redis | None = None


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global _db, _redis_client
    _db = ConnectionPool(
        conninfo=DATABASE_URL,
        min_size=1,
        max_size=int(os.getenv("MAX_WORKER_THREADS", "4")),
        open=True,  # establish connections at boot so readiness reflects real DB health
        timeout=5,
    )
    _redis_client = redis.Redis.from_url(REDIS_URL, decode_responses=True)
    yield
    if _db is not None:
        _db.close()
    if _redis_client is not None:
        _redis_client.close()


app = FastAPI(title="SecurePipeline Agent Service", version="0.1.0", lifespan=lifespan)


class HealthStatus(BaseModel):
    status: str
    service: str = "securepipeline-agent-service"
    checks: dict[str, str] = {}


@app.get("/healthz")
async def healthz() -> HealthStatus:
    return HealthStatus(status="ok")


@app.get("/readyz")
async def readyz() -> HealthStatus:
    checks: dict[str, str] = {}
    ok = True

    if _db is not None:
        try:
            with _db.connection() as conn:
                conn.execute("SELECT 1")
            checks["postgres"] = "up"
        except Exception:
            checks["postgres"] = "down"
            ok = False

    if _redis_client is not None:
        try:
            _redis_client.ping()
            checks["redis"] = "up"
        except Exception:
            checks["redis"] = "down"
            ok = False

    return HealthStatus(status="ok" if ok else "error", checks=checks)


if __name__ == "__main__":
    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",
        port=int(os.getenv("PORT", "8000")),
        log_level="info",
    )