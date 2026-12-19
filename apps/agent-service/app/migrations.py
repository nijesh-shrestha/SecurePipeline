"""Versioned PostgreSQL schema migrations for SecurePipeline.

The runner needs two filesystem artefacts: the idempotent base-schema bootstrap
(`scripts/init-db.sql`) and the versioned migration directory
(`apps/agent-service/migrations`). Both live at fixed paths *relative to a
layout root*, which is:

* the repository root when running from a source checkout, and
* ``/app`` inside the ``agent-service`` container image.

The root is therefore derived from this module's own resolved location (both
layouts place it at ``<root>/apps/agent-service/app/migrations.py`` or
``<root>/app/migrations.py``), never from the current working directory, and can
be overridden explicitly for unusual layouts.
"""

from __future__ import annotations

import argparse
import os
import time
from dataclasses import dataclass
from pathlib import Path

import psycopg
from psycopg_pool import ConnectionPool

from . import db

# A fixed application-specific advisory lock key. Keep stable across releases.
_MIGRATION_LOCK_ID = 734921001

# Artefact locations relative to the layout root.
_BOOTSTRAP_RELATIVE = Path("scripts") / "init-db.sql"
_MIGRATIONS_RELATIVE = Path("apps") / "agent-service" / "migrations"

# Explicit overrides for layouts that do not follow the two standard shapes.
_INIT_DB_SQL_ENV = "SECUREPIPELINE_INIT_DB_SQL"
_MIGRATIONS_DIR_ENV = "SECUREPIPELINE_MIGRATIONS_DIR"

# Anchored on this file's real path. Tests monkeypatch this to simulate layouts.
_MODULE_FILE = Path(__file__).resolve()


@dataclass(frozen=True)
class MigrationPaths:
    """Resolved filesystem locations required by :func:`run_migrations`."""

    root: Path | None
    init_db_sql: Path
    migrations_dir: Path

    def validate(self) -> MigrationPaths:
        """Fail fast with an actionable message when an artefact is missing."""
        if not self.init_db_sql.is_file():
            raise FileNotFoundError(
                f"Database bootstrap SQL not found: {self.init_db_sql}\n"
                "The migration runner expects 'scripts/init-db.sql' at the "
                "repository or image root. Point the runner at the real file "
                f"with {_INIT_DB_SQL_ENV}=/abs/path/to/init-db.sql."
            )
        if not self.migrations_dir.is_dir():
            raise FileNotFoundError(
                f"Migration directory not found: {self.migrations_dir}\n"
                "The migration runner expects 'apps/agent-service/migrations' "
                f"holding 'NNN_name.sql' files. Point it at the real directory "
                f"with {_MIGRATIONS_DIR_ENV}=/abs/path/to/migrations."
            )
        return self


def _layout_root() -> Path:
    """Return the directory that is expected to hold the migration artefacts.

    Walks up from this module's resolved path, so it never depends on the
    current working directory. The standard shapes are::

        source checkout: <repo>/apps/agent-service/app/migrations.py -> <repo>
        image:           /app/app/migrations.py                      -> /app

    The first ancestor holding *either* artefact wins, so that a partially
    damaged layout is still reported precisely (``MigrationPaths.validate``
    names the specific missing path) instead of being mistaken for an
    unknown layout.
    """
    tried: list[Path] = []

    for candidate in _MODULE_FILE.parents:
        tried.append(candidate)
        if (candidate / _BOOTSTRAP_RELATIVE).is_file() or (
            candidate / _MIGRATIONS_RELATIVE
        ).is_dir():
            return candidate

    searched = "\n  ".join(str(path) for path in tried)
    raise FileNotFoundError(
        "Could not locate the migration layout root: no ancestor of "
        f"{_MODULE_FILE} contains either '{_BOOTSTRAP_RELATIVE}' or "
        f"'{_MIGRATIONS_RELATIVE}'.\n"
        f"Searched:\n  {searched}\n"
        f"Override explicitly with {_INIT_DB_SQL_ENV} and "
        f"{_MIGRATIONS_DIR_ENV}."
    )


def _under_root(root: Path | None, relative: Path) -> Path:
    """Join ``relative`` onto ``root``; internal invariant guard."""
    if root is None:  # pragma: no cover - guarded by resolve_migration_paths
        raise RuntimeError("Migration layout root was not resolved")
    return root / relative


def resolve_migration_paths(
    *,
    root: str | os.PathLike[str] | None = None,
    init_db_sql: str | os.PathLike[str] | None = None,
    migrations_dir: str | os.PathLike[str] | None = None,
) -> MigrationPaths:
    """Resolve the migration artefacts for the current layout.

    Precedence per artefact: explicit argument, then environment variable, then
    the layout root (``root`` when given, otherwise :func:`_layout_root`). Every
    resolved path is validated before it is returned.
    """
    bootstrap_override = (
        init_db_sql if init_db_sql is not None else os.getenv(_INIT_DB_SQL_ENV)
    )
    migrations_override = (
        migrations_dir
        if migrations_dir is not None
        else os.getenv(_MIGRATIONS_DIR_ENV)
    )

    resolved_root = Path(root).resolve() if root is not None else None
    if resolved_root is None and (
        bootstrap_override is None or migrations_override is None
    ):
        resolved_root = _layout_root()

    paths = MigrationPaths(
        root=resolved_root,
        init_db_sql=(
            Path(bootstrap_override).resolve()
            if bootstrap_override is not None
            else _under_root(resolved_root, _BOOTSTRAP_RELATIVE)
        ),
        migrations_dir=(
            Path(migrations_override).resolve()
            if migrations_override is not None
            else _under_root(resolved_root, _MIGRATIONS_RELATIVE)
        ),
    )
    return paths.validate()


def run_migrations(
    pool: ConnectionPool | None = None,
    *,
    paths: MigrationPaths | None = None,
) -> None:
    """Bootstrap the base schema and apply each unapplied migration atomically.

    The transaction-scoped advisory lock serializes API/worker startup.
    A migration and its schema_migrations row commit together.

    When no ``pool`` is supplied this function owns the pool it creates and
    closes it again, so one-shot callers (CLI, Kubernetes Job/initContainer)
    cannot leak connections.
    """
    owned_pool = pool is None
    active_pool = pool or db.init_pool()

    try:
        resolved = (paths or resolve_migration_paths()).validate()
        migration_files = sorted(
            resolved.migrations_dir.glob("[0-9][0-9][0-9]_*.sql")
        )

        with active_pool.connection() as conn, conn.transaction():
            conn.execute(
                "SELECT pg_advisory_xact_lock(%s)",
                (_MIGRATION_LOCK_ID,),
            )

            # Preserve the existing idempotent base-schema bootstrap.
            conn.execute(
                resolved.init_db_sql.read_text(encoding="utf-8"), prepare=False
            )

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
    finally:
        if owned_pool:
            db.close_pool()


def main(argv: list[str] | None = None) -> int:
    """Apply migrations once, optionally waiting for PostgreSQL to be usable.

    Kubernetes initContainers and one-shot Jobs run before (or alongside) the
    database bootstrap that provisions roles and extensions, so they need a
    bounded wait instead of a restart storm. ``--wait-seconds`` (or
    ``MIGRATION_WAIT_SECONDS``) enables retrying connection/operational failures;
    permanent database errors (SQL, privilege, configuration) fail immediately
    instead of being retried for the whole budget. The default is a single
    attempt that fails fast, which is what CI wants.
    """
    parser = argparse.ArgumentParser(
        description="Apply the SecurePipeline PostgreSQL schema migrations."
    )
    parser.add_argument(
        "--wait-seconds",
        type=float,
        default=float(os.getenv("MIGRATION_WAIT_SECONDS", "0")),
        help="Total time to keep retrying before giving up (0 = single attempt).",
    )
    parser.add_argument(
        "--retry-interval-seconds",
        type=float,
        default=float(os.getenv("MIGRATION_RETRY_INTERVAL_SECONDS", "5")),
        help="Delay between retries while waiting for the database.",
    )
    parser.add_argument("--root", default=None, help="Layout root override.")
    parser.add_argument("--init-db-sql", default=None, help="Bootstrap SQL override.")
    parser.add_argument("--migrations-dir", default=None, help="Migrations directory.")
    args = parser.parse_args(argv)

    paths = resolve_migration_paths(
        root=args.root,
        init_db_sql=args.init_db_sql,
        migrations_dir=args.migrations_dir,
    )

    deadline = time.monotonic() + max(args.wait_seconds, 0.0)
    retry_interval = max(args.retry_interval_seconds, 0.0)
    attempt = 0

    while True:
        attempt += 1
        try:
            run_migrations(paths=paths)
        except (psycopg.OperationalError, psycopg.InterfaceError) as exc:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                print(
                    f"Migration attempt {attempt} failed and the wait budget is "
                    f"exhausted: {exc}",
                    flush=True,
                )
                raise
            delay = min(retry_interval, remaining)
            if delay >= remaining:
                # Sleeping would consume the remaining budget; do not start an
                # attempt past the deadline.
                print(
                    f"Migration attempt {attempt} failed and the wait budget is "
                    f"exhausted: {exc}",
                    flush=True,
                )
                raise
            print(
                f"Migration attempt {attempt} failed ({exc}); retrying in "
                f"{delay:g}s ({remaining:.0f}s of wait budget left)",
                flush=True,
            )
            time.sleep(delay)
            continue
        except psycopg.Error as exc:
            print(
                f"Migration attempt {attempt} failed with a non-retryable "
                f"database error: {exc}",
                flush=True,
            )
            raise

        print("Migrations applied successfully.", flush=True)
        return 0


if __name__ == "__main__":  # pragma: no cover - exercised via subprocess
    raise SystemExit(main())
