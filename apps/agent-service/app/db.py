"""Postgres + pgvector access for the agent service.

Handles: schema bootstrap on boot, RAG cosine-similarity search of
`security_rules`, and persisting `review_reports`.

Source of truth: Database_Schema_and_Data_Model.md §2 (DDL) and §5 (RAG query).
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from psycopg_pool import ConnectionPool

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://devsecops:devsecops_local@localhost:5432/devsecops_db",
)

# Path to the idempotent DDL. Re-run on boot if tables are missing.
_INIT_DB_SQL = Path(__file__).resolve().parents[2] / "scripts" / "init-db.sql"

_pool: ConnectionPool | None = None


def init_pool(max_size: int = 4) -> ConnectionPool:
    """Create (or return the existing) connection pool. Idempotent."""
    global _pool
    if _pool is None:
        _pool = ConnectionPool(
            conninfo=DATABASE_URL,
            min_size=1,
            max_size=max_size,
            open=True,
            timeout=5,
        )
    return _pool


def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


def ensure_schema() -> None:
    """Run init-db.sql on a fresh DB so the agent service is self-bootstrapping.

    The DDL is idempotent (CREATE IF NOT EXISTS), so re-running is safe.
    """
    pool = init_pool()
    if not _INIT_DB_SQL.exists():
        return  # schema owned by compose entrypoint; nothing local to run
    with pool.connection() as conn:
        conn.execute(_INIT_DB_SQL.read_text())


def search_security_rules(
    query_embedding: list[float], limit: int = 3, threshold: float = 0.75
) -> list[dict[str, Any]]:
    """RAG search: top-K security_rules with cosine similarity > threshold.

    Query mirrors Database_Schema_and_Data_Model.md §5:
        SELECT id, rule_title, content, 1-(embedding <=> $1) AS similarity
        FROM security_rules WHERE 1-(embedding <=> $1) > 0.75
        ORDER BY embedding <=> $1 ASC LIMIT 3;
    """
    pool = init_pool()
    vector_literal = "[" + ",".join(str(float(x)) for x in query_embedding) + "]"
    with pool.connection() as conn:
        rows = conn.execute(
            """
            SELECT id, rule_title, category, content,
                   1 - (embedding <=> %s::vector) AS similarity
            FROM security_rules
            WHERE 1 - (embedding <=> %s::vector) > %s
            ORDER BY embedding <=> %s::vector ASC
            LIMIT %s
            """,
            (vector_literal, vector_literal, threshold, vector_literal, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def upsert_repository(
    github_repo_id: int, full_name: str, default_branch: str = "main"
) -> int:
    """Ensure the repo row exists; returns its local `repositories.id`."""
    pool = init_pool()
    with pool.connection() as conn:
        row = conn.execute(
            """
            INSERT INTO repositories (github_repo_id, full_name, default_branch)
            VALUES (%s, %s, %s)
            ON CONFLICT (github_repo_id) DO UPDATE SET
                full_name = EXCLUDED.full_name,
                updated_at = CURRENT_TIMESTAMP
            RETURNING id
            """,
            (github_repo_id, full_name, default_branch),
        ).fetchone()
    return int(row[0])


def create_report(
    repo_id: int, pr_number: int, commit_sha: str, diff: str | None = None
) -> str:
    """Insert a PENDING review_report row; returns its UUID string."""
    pool = init_pool()
    with pool.connection() as conn:
        row = conn.execute(
            """
            INSERT INTO review_reports (repo_id, pr_number, commit_sha, diff, status)
            VALUES (%s, %s, %s, %s, 'PENDING')
            RETURNING id
            """,
            (repo_id, pr_number, commit_sha, diff),
        ).fetchone()
    return str(row[0])


def update_report(
    report_id: str,
    *,
    status: str | None = None,
    vulnerabilities: list[dict] | None = None,
    performance_issues: list[dict] | None = None,
    generated_tests: str | None = None,
    diff: str | None = None,
    execution_time_ms: int | None = None,
) -> None:
    """Update selected fields of a review_report row."""
    pool = init_pool()
    assignments: list[str] = []
    params: list[Any] = []
    if status is not None:
        assignments.append("status = %s")
        params.append(status)
    if vulnerabilities is not None:
        assignments.append("vulnerabilities = %s::jsonb")
        params.append(vulnerabilities)
    if performance_issues is not None:
        assignments.append("performance_issues = %s::jsonb")
        params.append(performance_issues)
    if generated_tests is not None:
        assignments.append("generated_tests = %s")
        params.append(generated_tests)
    if diff is not None:
        assignments.append("diff = %s")
        params.append(diff)
    if execution_time_ms is not None:
        assignments.append("execution_time_ms = %s")
        params.append(execution_time_ms)
    if not assignments:
        return
    assignments.append("updated_at = CURRENT_TIMESTAMP")
    params.append(report_id)
    with pool.connection() as conn:
        conn.execute(f"UPDATE review_reports SET {', '.join(assignments)} WHERE id = %s", params)
