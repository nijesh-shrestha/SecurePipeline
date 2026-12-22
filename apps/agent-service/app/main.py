"""SecurePipeline agent-service bootstrap.

Exposes liveness/readiness plus the rules & RAG HTTP endpoints consumed by the
dashboard, and (optionally) runs the ADK PR-review worker as a background
thread when ``START_WORKER=1`` (local compose single-container mode).
"""

from __future__ import annotations

import logging
import os
import threading
from contextlib import asynccontextmanager

import psycopg
import redis
import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Response, status
from psycopg_pool import ConnectionPool, PoolTimeout
from pydantic import BaseModel, Field
from redis.exceptions import RedisError

from . import db
from .auth import get_current_user
from .auth import router as auth_router
from .queue import get_redis
from .redis_startup import RedisRetryPolicy, wait_for_redis

# Module logger. (`from fastapi import logger` yields the fastapi.logger *module*,
# which has no .info/.warning/.exception attributes — every log call in the
# worker-crash and shutdown paths used to raise AttributeError.)
logger = logging.getLogger(__name__)

_db: ConnectionPool | None = None
_redis_client: redis.Redis | None = None
_redis_startup_stop_event: threading.Event | None = None
_redis_startup_thread: threading.Thread | None = None
_worker_thread: threading.Thread | None = None
_worker_stop_event: threading.Event | None = None


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global _db, _redis_client, _worker_thread, _worker_stop_event
    global _redis_startup_stop_event, _redis_startup_thread

    _db = db.init_pool(max_size=int(os.getenv("MAX_WORKER_THREADS", "4")))

    try:
        # Redis is initialized lazily (redis-py connects on the first command).
        # Wait for it with bounded exponential backoff in a background thread so
        # a cold-start DNS/connection failure cannot crash the process or block
        # liveness probes. Readiness keeps probing the real dependency.
        try:
            _redis_client = get_redis()
        except (RedisError, OSError) as exc:
            logger.warning(
                "Could not construct Redis client during startup (%s: %s); "
                "continuing unready",
                type(exc).__name__,
                exc,
            )
            _redis_client = None

        if _redis_client is not None:
            _app.state.redis = _redis_client

        redis_stop_event = threading.Event()
        _redis_startup_stop_event = redis_stop_event
        initial_redis_client = _redis_client

        def _publish_redis_client(client: redis.Redis) -> None:
            global _redis_client

            if redis_stop_event.is_set():
                try:
                    client.close()
                except Exception:
                    logger.debug("Failed closing late Redis client", exc_info=True)
                return
            _redis_client = client
            _app.state.redis = client

        def _wait_for_redis() -> None:
            try:
                ready = wait_for_redis(
                    initial_redis_client,
                    client_factory=get_redis if initial_redis_client is None else None,
                    on_client=_publish_redis_client,
                    policy=RedisRetryPolicy.from_env(),
                    stop_event=redis_stop_event,
                )
            except Exception:
                logger.exception("Redis startup readiness check crashed")
                return

            if ready:
                logger.info("Redis is available for the agent service")
            elif not redis_stop_event.is_set():
                # Keep serving liveness/readiness; a later /readyz probe can
                # still observe recovery without a pod restart.
                logger.warning(
                    "Redis unavailable after bounded startup retries; "
                    "continuing unready so recovery can be observed by readiness"
                )

        _redis_startup_thread = threading.Thread(
            target=_wait_for_redis,
            daemon=True,
            name="redis-startup-retry",
        )
        _redis_startup_thread.start()

        run_migrations_on_startup = os.getenv(
            "RUN_MIGRATIONS",
            "0" if os.getenv("ENVIRONMENT") == "production" else "1",
        )
        if run_migrations_on_startup not in {"0", "1"}:
            raise RuntimeError("RUN_MIGRATIONS must be 0 or 1")
        if run_migrations_on_startup == "1":
            from .migrations import run_migrations

            run_migrations(_db)

        if os.getenv("START_WORKER", "0") == "1":
            from . import worker as worker_mod

            _worker_stop_event = threading.Event()

            def _run() -> None:
                try:
                    worker_mod.run_forever(_worker_stop_event)
                except Exception:
                    logger.exception("Agent worker crashed")

            _worker_thread = threading.Thread(
                target=_run,
                daemon=False,
                name="adk-worker",
            )
            _worker_thread.start()

        yield

    finally:
        # Stop Redis startup retries first; the backoff wait is interruptible.
        if _redis_startup_stop_event is not None:
            _redis_startup_stop_event.set()
        if _redis_startup_thread is not None:
            _redis_startup_thread.join(timeout=5)
            if _redis_startup_thread.is_alive():
                logger.warning(
                    "Redis startup retry thread still running after shutdown wait"
                )

        # Signal the worker to stop after its current job.
        if _worker_stop_event is not None:
            _worker_stop_event.set()

        # Wait until the worker has completely stopped, but never longer than the
        # shutdown budget: a hung external call must not turn SIGTERM into
        # SIGKILL. Kubernetes terminationGracePeriodSeconds is set well above
        # this value (see the agent Deployment).
        if _worker_thread is not None:
            shutdown_timeout = float(os.getenv("WORKER_SHUTDOWN_TIMEOUT_SECONDS", "25"))
            _worker_thread.join(timeout=shutdown_timeout)
            if _worker_thread.is_alive():
                logger.warning(
                    "Agent worker still running after %.0fs; shutting down anyway",
                    shutdown_timeout,
                )
            else:
                logger.info("Agent worker stopped successfully")

        # Close resources only after the worker has stopped.
        if _redis_client is not None:
            try:
                _redis_client.close()
            except Exception:
                logger.warning("Failed to close Redis client", exc_info=True)
            _redis_client = None

        db.close_pool()

        _redis_startup_thread = None
        _redis_startup_stop_event = None
        _worker_thread = None
        _worker_stop_event = None


app = FastAPI(title="SecurePipeline Agent Service", version="0.1.0", lifespan=lifespan)
app.include_router(auth_router)


class HealthStatus(BaseModel):
    status: str
    service: str = "securepipeline-agent-service"
    checks: dict[str, str] = {}


@app.get("/healthz")
async def healthz() -> HealthStatus:
    return HealthStatus(status="ok")


@app.get("/readyz")
def readyz(response: Response) -> HealthStatus:
    """Readiness: 200 only when every required dependency is usable.

    This endpoint is deliberately synchronous so FastAPI runs it in the worker
    threadpool: a slow/blocked Redis or PostgreSQL connection check cannot block
    the event loop or delay /healthz liveness probes.

    Liveness deliberately stays dependency-free so a broken dependency does not
    trigger a container restart loop; it takes the pod out of the Service
    endpoints instead.
    """
    checks: dict[str, str] = {}
    ready = True

    if _db is None:
        checks["postgres"] = "down"
        ready = False
    else:
        try:
            with _db.connection() as conn:
                conn.execute("SELECT 1")
            checks["postgres"] = "up"
        except (psycopg.Error, PoolTimeout, OSError):
            checks["postgres"] = "down"
            ready = False

    if _redis_client is None:
        checks["redis"] = "down"
        ready = False
    else:
        try:
            if not _redis_client.ping():
                raise redis.exceptions.ConnectionError(
                    "Redis PING returned a falsy response"
                )
            checks["redis"] = "up"
        except (RedisError, OSError):
            checks["redis"] = "down"
            ready = False

    if not ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return HealthStatus(status="ok" if ready else "error", checks=checks)


# ---------------------------------------------------------------------------
# Rules CRUD + RAG search — consumed by the dashboard Rules & Settings pages.
# ---------------------------------------------------------------------------


class RuleCreate(BaseModel):
    rule_title: str
    category: str = "Custom Policy"
    content: str


class RuleOut(BaseModel):
    id: int
    rule_title: str
    category: str
    content: str
    has_embedding: bool = False
    created_at: str | None = None


@app.get("/api/v1/rules")
async def list_rules(
    limit: int = 100,
    offset: int = 0,
    current_user: dict = Depends(get_current_user),
) -> list[RuleOut]:
    if _db is None:
        raise HTTPException(503, "database not ready")
    with _db.connection() as conn:
        rows = conn.execute(
            "SELECT id, rule_title, category, content, "
            "(embedding IS NOT NULL) AS has_embedding, created_at::text "
            "FROM security_rules ORDER BY id LIMIT %s OFFSET %s",
            (limit, offset),
        ).fetchall()
    return [
        RuleOut(
            id=r[0],
            rule_title=r[1],
            category=r[2],
            content=r[3],
            has_embedding=r[4],
            created_at=r[5],
        )
        for r in rows
    ]


@app.post("/api/v1/rules", status_code=201)
async def create_rule(
    rule: RuleCreate,
    current_user: dict = Depends(get_current_user),
) -> RuleOut:
    """Create a rule, generating its embedding via Gemini on the fly."""
    if current_user["platform_role"] != "admin":
        raise HTTPException(
            status_code=403,
            detail="You do not have permission to perform this action.",
        )
    if _db is None:
        raise HTTPException(503, "database not ready")
    from .llm import GeminiClient

    embedding = GeminiClient().embed(rule.content)
    vector_literal = "[" + ",".join(str(float(x)) for x in embedding) + "]"
    with _db.connection() as conn:
        row = conn.execute(
            "INSERT INTO security_rules (rule_title, category, content, embedding) "
            "VALUES (%s, %s, %s, %s::vector) RETURNING id, rule_title, category, content",
            (rule.rule_title, rule.category, rule.content, vector_literal),
        ).fetchone()
    return RuleOut(
        id=row[0],
        rule_title=row[1],
        category=row[2],
        content=row[3],
        has_embedding=True,
    )


class RagSearchRequest(BaseModel):
    query: str
    limit: int = Field(default=3, ge=1, le=10)


@app.post("/api/v1/rag/search")
async def rag_search(
    req: RagSearchRequest,
    current_user: dict = Depends(get_current_user),
) -> list[dict]:
    """Embed a query and return the top matching security rules."""
    if _db is None:
        raise HTTPException(503, "database not ready")
    from .llm import GeminiClient

    embedding = GeminiClient().embed(req.query)
    rules = db.search_security_rules(embedding, limit=req.limit)
    return rules


# ---------------------------------------------------------------------------
# Settings — masked config summary for the dashboard Settings page.
# ---------------------------------------------------------------------------


class SettingsOut(BaseModel):
    github_app_configured: bool
    github_app_id: str | None = None
    gemini_configured: bool
    agent_status: str = "ready"


@app.get("/api/v1/settings")
async def get_settings(
    current_user: dict = Depends(get_current_user),
) -> SettingsOut:
    """Summarise which external integrations are configured (never reveal secrets)."""
    return SettingsOut(
        github_app_configured=bool(
            os.getenv("GITHUB_APP_ID") and os.getenv("GITHUB_APP_PRIVATE_KEY")
        ),
        github_app_id=os.getenv("GITHUB_APP_ID") or None,
        gemini_configured=bool(os.getenv("GEMINI_API_KEY")),
    )


# ---------------------------------------------------------------------------
# Reports, repositories & metrics — consumed by the dashboard.
# ---------------------------------------------------------------------------


@app.get("/api/v1/reports")
async def list_reports(
    limit: int = 50,
    offset: int = 0,
    current_user: dict = Depends(get_current_user),
) -> list[dict]:
    """Recent review reports, joined to their repo full_name, newest first."""
    if _db is None:
        raise HTTPException(503, "database not ready")
    with _db.connection() as conn:
        rows = conn.execute(
            """
            SELECT r.id::text, r.repo_id, r.pr_number, r.commit_sha, r.status,
                   r.execution_time_ms, r.created_at::text, r.updated_at::text,
                   COALESCE(repo.full_name, '(unknown repo)'),
                   r.vulnerabilities::text, r.performance_issues::text, r.diff
            FROM review_reports r
            LEFT JOIN repositories repo ON repo.id = r.repo_id
            WHERE %s = 'admin'
               OR EXISTS (
                    SELECT 1
                    FROM repository_memberships rm
                    WHERE rm.repository_id = r.repo_id
                      AND rm.user_id = %s
               )
            ORDER BY r.created_at DESC
            LIMIT %s OFFSET %s
            """,
            (
                current_user["platform_role"],
                current_user["id"],
                limit,
                offset,
            ),
        ).fetchall()
    return [_report_row_to_dict(row) for row in rows]


@app.get("/api/v1/reports/{report_id}")
async def get_report(
    report_id: str,
    current_user: dict = Depends(get_current_user),
) -> dict:
    """Full report detail including vulnerabilities, perf issues and generated tests."""
    if _db is None:
        raise HTTPException(503, "database not ready")
    with _db.connection() as conn:
        row = conn.execute(
            """
            SELECT r.id::text, r.repo_id, r.pr_number, r.commit_sha, r.status,
                   r.execution_time_ms, r.created_at::text, r.updated_at::text,
                   COALESCE(repo.full_name, '(unknown repo)'),
                   r.vulnerabilities::text, r.performance_issues::text,
                   r.generated_tests, r.diff,
                   CASE
                       WHEN %s = 'admin' THEN TRUE
                       ELSE EXISTS (
                           SELECT 1
                           FROM repository_memberships rm
                           WHERE rm.repository_id = r.repo_id
                             AND rm.user_id = %s
                       )
                   END AS has_access
            FROM review_reports r
            LEFT JOIN repositories repo ON repo.id = r.repo_id
            WHERE r.id = %s
            """,
            (
                current_user["platform_role"],
                current_user["id"],
                report_id,
            ),
        ).fetchone()
    if row is None:
        raise HTTPException(404, "report not found")
    if not row[13]:
        raise HTTPException(403, "You do not have access to this report.")
    return _report_row_to_dict(row, include_detail=True)


@app.get("/api/v1/repositories")
async def list_repositories(
    current_user: dict = Depends(get_current_user),
) -> list[dict]:
    """Repositories with scan counts and their latest report status."""
    if _db is None:
        raise HTTPException(503, "database not ready")
    with _db.connection() as conn:
        rows = conn.execute(
            """
            SELECT repo.id, repo.github_repo_id, repo.full_name,
                   repo.default_branch, repo.is_active, repo.created_at::text,
                   COUNT(rep.id) FILTER (WHERE rep.id IS NOT NULL) AS report_count,
                   (SELECT rep2.status FROM review_reports rep2
                    WHERE rep2.repo_id = repo.id
                    ORDER BY rep2.created_at DESC LIMIT 1) AS last_status
            FROM repositories repo
            LEFT JOIN review_reports rep ON rep.repo_id = repo.id
            WHERE %s = 'admin'
               OR EXISTS (
                    SELECT 1
                    FROM repository_memberships rm
                    WHERE rm.repository_id = repo.id
                      AND rm.user_id = %s
               )
            GROUP BY repo.id
            ORDER BY repo.updated_at DESC
            """,
            (current_user["platform_role"], current_user["id"]),
        ).fetchall()
    result: list[dict] = []
    for r in rows:
        result.append(
            {
                "id": r[0],
                "github_repo_id": r[1],
                "full_name": r[2],
                "default_branch": r[3],
                "is_active": r[4],
                "created_at": r[5],
                "report_count": int(r[6] or 0),
                "last_status": r[7],
            }
        )
    return result


@app.get("/api/v1/metrics")
async def queue_metrics(
    current_user: dict = Depends(get_current_user),
) -> dict:
    """Live Redis queue/worker metrics for the dashboard status bar & overview."""
    if current_user["platform_role"] != "admin":
        raise HTTPException(
            status_code=403,
            detail="You do not have permission to perform this action.",
        )
    if _redis_client is None:
        raise HTTPException(503, "redis not ready")
    try:
        queue_depth = _redis_client.llen("pr:queue")
        dlq_depth = _redis_client.llen("pr:dlq")
        # SCAN rather than KEYS: the agent ACL grants +scan (not +keys), and
        # KEYS blocks the single-threaded server for the whole keyspace.
        active_sessions = sum(
            1 for _ in _redis_client.scan_iter(match="agent:session:*", count=500)
        )
    except Exception as exc:
        raise HTTPException(503, f"redis error: {exc}") from exc
    return {
        "pr_queue_depth": queue_depth,
        "pr_dlq_depth": dlq_depth,
        "active_sessions": active_sessions,
    }


def _report_row_to_dict(row: tuple, include_detail: bool = False) -> dict:
    """Convert a joined review_reports row into a JSON-serializable dict."""
    import json

    payload = {
        "id": row[0],
        "repo_id": row[1],
        "pr_number": row[2],
        "commit_sha": row[3],
        "status": row[4],
        "execution_time_ms": row[5],
        "created_at": row[6],
        "repo_name": row[8],
        "vulnerabilities": json.loads(row[9] or "[]"),
        "performance_issues": json.loads(row[10] or "[]"),
        "diff": row[11] if not include_detail else row[12],
    }

    if include_detail:
        payload["generated_tests"] = row[11]

    return payload


if __name__ == "__main__":
    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",
        port=int(os.getenv("PORT", "8000")),
        log_level="info",
    )
