"""Tests for the migration CLI and for pool ownership in ``run_migrations``.

The CLI is what the Kubernetes initContainer and docker-compose run, so its
retry/wait semantics and its connection-pool handling are part of the
operational contract. No database is required: the pool is replaced with a
recording double.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import psycopg
import pytest

from app import db, migrations
from app.migrations import main, run_migrations

REPO_ROOT = Path(__file__).resolve().parents[3]


class _TxCtx:
    def __enter__(self) -> None:
        return None

    def __exit__(
        self, exc_type: object, exc: object, tb: object
    ) -> Literal[False]:
        return False


class _FakeConn:
    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[str] = []
        self._error = error

    def execute(self, statement: str, params: object = None, **kwargs: object) -> _FakeConn:
        if self._error is not None:
            raise self._error
        self.calls.append(statement)
        return self

    def fetchall(self) -> list[tuple[str]]:
        return []

    def transaction(self) -> _TxCtx:
        return _TxCtx()


class _ConnCtx:
    def __init__(self, conn: _FakeConn) -> None:
        self._conn = conn

    def __enter__(self) -> _FakeConn:
        return self._conn

    def __exit__(
        self, exc_type: object, exc: object, tb: object
    ) -> Literal[False]:
        return False


class _FakePool:
    def __init__(self, conn: _FakeConn) -> None:
        self._conn = conn

    def connection(self) -> _ConnCtx:
        return _ConnCtx(self._conn)


@pytest.fixture
def fake_pool(monkeypatch: pytest.MonkeyPatch) -> _FakePool:
    pool = _FakePool(_FakeConn())
    monkeypatch.setattr(migrations.db, "init_pool", lambda *a, **k: pool)
    return pool


def test_run_migrations_closes_a_pool_it_created(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool: Any = _FakePool(_FakeConn())
    closed: list[bool] = []
    monkeypatch.setattr(migrations.db, "init_pool", lambda *a, **k: pool)
    monkeypatch.setattr(migrations.db, "close_pool", lambda: closed.append(True))

    run_migrations(paths=migrations.resolve_migration_paths(root=REPO_ROOT))

    assert closed == [True], "a self-created pool must be closed by the runner"


def test_run_migrations_leaves_a_caller_supplied_pool_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool: Any = _FakePool(_FakeConn())
    closed: list[bool] = []
    monkeypatch.setattr(migrations.db, "close_pool", lambda: closed.append(True))

    run_migrations(pool=pool, paths=migrations.resolve_migration_paths(root=REPO_ROOT))

    assert closed == [], "an injected pool is owned by the caller"


def test_cli_applies_migrations_once(fake_pool: _FakePool) -> None:
    exit_code = main(["--root", str(REPO_ROOT), "--wait-seconds", "0"])

    assert exit_code == 0
    assert any("pg_advisory_xact_lock" in call for call in fake_pool._conn.calls)


def test_cli_fails_immediately_without_a_wait_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts: list[int] = []

    def _boom(*args: object, **kwargs: object) -> None:
        attempts.append(1)
        raise psycopg.OperationalError("database system is starting up")

    monkeypatch.setattr(migrations.db, "init_pool", _boom)

    with pytest.raises(psycopg.OperationalError):
        main(["--root", str(REPO_ROOT), "--wait-seconds", "0"])

    assert len(attempts) == 1


def test_cli_retries_until_the_wait_budget_is_spent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts: list[int] = []

    def _boom(*args: object, **kwargs: object) -> None:
        attempts.append(1)
        raise psycopg.OperationalError("database system is starting up")

    monkeypatch.setattr(migrations.db, "init_pool", _boom)

    with pytest.raises(psycopg.OperationalError):
        main(
            [
                "--root",
                str(REPO_ROOT),
                "--wait-seconds",
                "0.05",
                "--retry-interval-seconds",
                "0.01",
            ]
        )

    assert len(attempts) > 1, "the CLI must keep retrying while budget remains"


def test_cli_succeeds_after_a_transient_connection_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool = _FakePool(_FakeConn())
    calls: list[int] = []

    def _flaky(*args: object, **kwargs: object) -> _FakePool:
        calls.append(1)
        if len(calls) == 1:
            raise psycopg.OperationalError("the database system is starting up")
        return pool

    monkeypatch.setattr(migrations.db, "init_pool", _flaky)

    assert (
        main(
            [
                "--root",
                str(REPO_ROOT),
                "--wait-seconds",
                "1",
                "--retry-interval-seconds",
                "0.01",
            ]
        )
        == 0
    )
    assert len(calls) == 2


def test_cli_fails_fast_on_non_retryable_database_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts: list[int] = []

    def _denied(*args: object, **kwargs: object) -> None:
        attempts.append(1)
        raise psycopg.errors.InsufficientPrivilege("permission denied for schema public")

    monkeypatch.setattr(migrations.db, "init_pool", _denied)

    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        main(
            [
                "--root",
                str(REPO_ROOT),
                "--wait-seconds",
                "30",
                "--retry-interval-seconds",
                "1",
            ]
        )

    assert len(attempts) == 1, "permanent SQL/privilege errors must not be retried"


def test_cli_does_not_start_an_attempt_after_the_wait_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts: list[int] = []

    def _boom(*args: object, **kwargs: object) -> None:
        attempts.append(1)
        raise psycopg.OperationalError("connection refused")

    monkeypatch.setattr(migrations.db, "init_pool", _boom)

    with pytest.raises(psycopg.OperationalError):
        main(
            [
                "--root",
                str(REPO_ROOT),
                "--wait-seconds",
                "0.05",
                "--retry-interval-seconds",
                "1",  # longer than the whole budget
            ]
        )

    assert len(attempts) == 1


def test_cli_honours_explicit_artefact_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bootstrap = tmp_path / "bootstrap.sql"
    bootstrap.write_text("-- OVERRIDE-BOOTSTRAP-MARKER\n", encoding="utf-8")
    migration_dir = tmp_path / "migrations"
    migration_dir.mkdir()
    (migration_dir / "001_probe.sql").write_text(
        "-- OVERRIDE-MIGRATION-MARKER\n", encoding="utf-8"
    )

    pool = _FakePool(_FakeConn())
    monkeypatch.setattr(migrations.db, "init_pool", lambda *a, **k: pool)

    assert (
        main(
            [
                "--init-db-sql",
                str(bootstrap),
                "--migrations-dir",
                str(migration_dir),
                "--wait-seconds",
                "0",
            ]
        )
        == 0
    )

    executed = "\n".join(pool._conn.calls)
    assert "OVERRIDE-BOOTSTRAP-MARKER" in executed
    assert "OVERRIDE-MIGRATION-MARKER" in executed


def test_init_pool_applies_bounded_timeouts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    class _Recorder:
        def __init__(self, **kwargs: object) -> None:
            captured.update(kwargs)

    monkeypatch.setattr(db, "ConnectionPool", _Recorder)
    monkeypatch.setattr(db, "_pool", None)

    db.init_pool(max_size=2)

    kwargs = captured["kwargs"]
    assert isinstance(kwargs, dict)
    options = kwargs["options"]
    assert "statement_timeout=" in options
    assert "lock_timeout=" in options
    assert "idle_in_transaction_session_timeout=" in options
    assert kwargs["connect_timeout"] >= 1

    monkeypatch.setattr(db, "_pool", None)
