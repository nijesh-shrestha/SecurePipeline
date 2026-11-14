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
from psycopg import sql
from psycopg.types.json import Jsonb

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
    """
    Create a review report or reuse the existing report for the same PR commit.

    Returns the report UUID string.
    """
    pool = init_pool()

    with pool.connection() as conn:
        row = conn.execute(
            """
            INSERT INTO review_reports (
                repo_id,
                pr_number,
                commit_sha,
                diff,
                status
            )
            VALUES (%s, %s, %s, %s, 'PENDING')
            ON CONFLICT (repo_id, pr_number, commit_sha)
            DO NOTHING
            RETURNING id
            """,
            (repo_id, pr_number, commit_sha, diff),
        ).fetchone()

        if row is None:
            row = conn.execute(
                """
                SELECT id
                FROM review_reports
                WHERE repo_id = %s
                  AND pr_number = %s
                  AND commit_sha = %s
                """,
                (repo_id, pr_number, commit_sha),
            ).fetchone()

    if row is None:
        raise RuntimeError(
            f"Unable to create or retrieve report for PR #{pr_number}"
        )

    return str(row[0])


def get_report_status(report_id: str) -> str | None:
    """Return the current status of a review report."""
    pool = init_pool()

    with pool.connection() as conn:
        row = conn.execute(
            """
            SELECT status
            FROM review_reports
            WHERE id = %s
            """,
            (report_id,),
        ).fetchone()

    return row[0] if row else None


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

    updates: list[tuple[str, Any]] = []

    if status is not None:
        updates.append(("status", status))

    if vulnerabilities is not None:
        updates.append(("vulnerabilities", Jsonb(vulnerabilities)))

    if performance_issues is not None:
        updates.append(("performance_issues", Jsonb(performance_issues)))

    if generated_tests is not None:
        updates.append(("generated_tests", generated_tests))

    if diff is not None:
        updates.append(("diff", diff))

    if execution_time_ms is not None:
        updates.append(("execution_time_ms", execution_time_ms))

    if not updates:
        return

    assignments = [
        sql.SQL("{} = {}").format(
            sql.Identifier(column),
            sql.SQL("%s::jsonb") if column in {
                "vulnerabilities",
                "performance_issues",
            } else sql.SQL("%s"),
        )
        for column, _ in updates
    ]

    query = sql.SQL(
        "UPDATE review_reports SET {} , updated_at = CURRENT_TIMESTAMP WHERE id = %s"
    ).format(sql.SQL(", ").join(assignments))

    params = [value for _, value in updates]
    params.append(report_id)

    with pool.connection() as conn:
        # Reviewed: query uses psycopg.sql composition with controlled identifiers
        # and parameterized values. No untrusted SQL fragments are accepted.
        conn.execute(query, params)  # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query