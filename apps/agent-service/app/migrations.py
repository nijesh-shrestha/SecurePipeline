"""Versioned PostgreSQL schema migrations for SecurePipeline."""
from __future__ import annotations

from pathlib import Path

from psycopg_pool import ConnectionPool

from . import db

# A fixed application-specific advisory lock key. Keep stable across releases.
_MIGRATION_LOCK_ID = 734921001

_REPO_ROOT = Path(__file__).resolve().parents[3]
_INIT_DB_SQL = _REPO_ROOT / "scripts" / "init-db.sql"
_MIGRATIONS_DIR = _REPO_ROOT / "apps" / "agent-service" / "migrations"


def run_migrations(pool: ConnectionPool | None = None) -> None:
    """Bootstrap the base schema and apply each unapplied migration atomically.

    The transaction-scoped advisory lock serializes API/worker startup.
    A migration and its schema_migrations row commit together.
    """
    active_pool = pool or db.init_pool()

    if not _INIT_DB_SQL.is_file():
        raise FileNotFoundError(f"Database bootstrap SQL not found: {_INIT_DB_SQL}")
    if not _MIGRATIONS_DIR.is_dir():
        raise FileNotFoundError(f"Migration directory not found: {_MIGRATIONS_DIR}")

    migration_files = sorted(_MIGRATIONS_DIR.glob("[0-9][0-9][0-9]_*.sql"))

    with active_pool.connection() as conn:
        with conn.transaction():
            conn.execute(
                "SELECT pg_advisory_xact_lock(%s)",
                (_MIGRATION_LOCK_ID,),
            )

            # Preserve the existing idempotent base-schema bootstrap.
            conn.execute(_INIT_DB_SQL.read_text(encoding="utf-8"), prepare=False)

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version    VARCHAR(50) PRIMARY KEY,
                    name       VARCHAR(255) NOT NULL,
                    applied_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )

            applied = {
                row[0]
                for row in conn.execute(
                    "SELECT version FROM schema_migrations"
                ).fetchall()
            }

            for migration_file in migration_files:
                version, name = migration_file.stem.split("_", 1)
                if version in applied:
                    continue

                migration_sql = migration_file.read_text(encoding="utf-8")
                conn.execute(migration_sql, prepare=False)
                conn.execute(
                    """
                    INSERT INTO schema_migrations (version, name)
                    VALUES (%s, %s)
                    """,
                    (version, name),
                )
