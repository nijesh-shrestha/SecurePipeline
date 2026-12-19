"""Tests for migration artefact path resolution and runner ordering.

These tests never touch a database: the runner is exercised against a fake pool
that records the statements it is handed, so transaction ordering, advisory
locking and idempotency are verified without PostgreSQL credentials.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Literal, Self

import pytest

from app import migrations
from app.migrations import MigrationPaths, resolve_migration_paths, run_migrations

REPO_ROOT = Path(__file__).resolve().parents[3]

BOOTSTRAP_SQL = "-- bootstrap\nCREATE TABLE IF NOT EXISTS bootstrap_probe (id int);\n"
MIGRATION_SQL = "-- migration\nCREATE TABLE IF NOT EXISTS migration_probe (id int);\n"


# ---------------------------------------------------------------------------
# Fixtures / helpers: build the two supported layouts under tmp_path.
# ---------------------------------------------------------------------------


def _build_layout(root: Path, module_relpath: Path) -> Path:
    """Create ``root`` with both artefacts plus a module file at ``module_relpath``."""
    (root / "scripts").mkdir(parents=True)
    (root / "scripts" / "init-db.sql").write_text(BOOTSTRAP_SQL, encoding="utf-8")

    migrations_dir = root / "apps" / "agent-service" / "migrations"
    migrations_dir.mkdir(parents=True)
    (migrations_dir / "001_auth_and_authorization.sql").write_text(
        MIGRATION_SQL, encoding="utf-8"
    )

    module_file = root / module_relpath
    module_file.parent.mkdir(parents=True, exist_ok=True)
    module_file.write_text("# placeholder\n", encoding="utf-8")
    return module_file


@pytest.fixture
def repository_layout(tmp_path, monkeypatch):
    """Simulate a source checkout: <repo>/apps/agent-service/app/migrations.py."""
    module_file = _build_layout(tmp_path, Path("apps/agent-service/app/migrations.py"))
    monkeypatch.setattr(migrations, "_MODULE_FILE", module_file)
    return tmp_path, module_file


@pytest.fixture
def image_layout(tmp_path, monkeypatch):
    """Simulate the container image: /app/app/migrations.py with /app as root."""
    module_file = _build_layout(tmp_path, Path("app/migrations.py"))
    monkeypatch.setattr(migrations, "_MODULE_FILE", module_file)
    return tmp_path, module_file


@pytest.fixture(autouse=True)
def _clear_overrides(monkeypatch):
    """Never let an ambient override leak into a layout-discovery test."""
    monkeypatch.delenv(migrations._INIT_DB_SQL_ENV, raising=False)
    monkeypatch.delenv(migrations._MIGRATIONS_DIR_ENV, raising=False)


# ---------------------------------------------------------------------------
# Layout resolution
# ---------------------------------------------------------------------------


def test_resolves_repository_layout(repository_layout):
    root, _ = repository_layout

    paths = resolve_migration_paths()

    assert paths.root == root
    assert paths.init_db_sql == root / "scripts" / "init-db.sql"
    assert paths.migrations_dir == root / "apps" / "agent-service" / "migrations"
    assert paths.init_db_sql.is_file()
    assert paths.migrations_dir.is_dir()


def test_resolves_image_layout(image_layout):
    root, _ = image_layout

    paths = resolve_migration_paths()

    assert paths.root == root
    assert paths.init_db_sql == root / "scripts" / "init-db.sql"
    assert paths.migrations_dir == root / "apps" / "agent-service" / "migrations"


def test_resolution_is_independent_of_working_directory(repository_layout, monkeypatch, tmp_path_factory):
    root, _ = repository_layout
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    monkeypatch.chdir(elsewhere)

    paths = resolve_migration_paths()

    assert paths.root == root
    assert Path.cwd() == elsewhere


def test_resolves_this_checkout():
    """Regression guard for the real source tree (the historical bug)."""
    paths = resolve_migration_paths()

    assert paths.root == REPO_ROOT
    assert paths.init_db_sql == REPO_ROOT / "scripts" / "init-db.sql"
    assert paths.migrations_dir == REPO_ROOT / "apps" / "agent-service" / "migrations"
    assert paths.init_db_sql.is_file()
    assert sorted(p.name for p in paths.migrations_dir.glob("[0-9][0-9][0-9]_*.sql"))


def test_explicit_root_override_skips_discovery(repository_layout, monkeypatch, tmp_path):
    # Point the module far away so ancestor discovery could not possibly work.
    monkeypatch.setattr(migrations, "_MODULE_FILE", tmp_path / "nowhere" / "x.py")

    other_root = tmp_path / "other"
    (other_root / "scripts").mkdir(parents=True)
    (other_root / "scripts" / "init-db.sql").write_text(BOOTSTRAP_SQL, encoding="utf-8")
    (other_root / "apps" / "agent-service" / "migrations").mkdir(parents=True)

    paths = resolve_migration_paths(root=other_root)

    assert paths.root == other_root
    assert paths.init_db_sql == other_root / "scripts" / "init-db.sql"
    assert paths.migrations_dir == other_root / "apps" / "agent-service" / "migrations"


def test_environment_overrides_take_precedence(monkeypatch, tmp_path):
    override_dir = tmp_path / "custom"
    override_dir.mkdir()
    custom_sql = override_dir / "bootstrap-custom.sql"
    custom_sql.write_text(BOOTSTRAP_SQL, encoding="utf-8")
    custom_migrations = override_dir / "migrations"
    custom_migrations.mkdir()

    monkeypatch.setenv(migrations._INIT_DB_SQL_ENV, str(custom_sql))
    monkeypatch.setenv(migrations._MIGRATIONS_DIR_ENV, str(custom_migrations))

    paths = resolve_migration_paths()

    assert paths.init_db_sql == custom_sql
    assert paths.migrations_dir == custom_migrations
    # Both artefacts were overridden, so no layout discovery was needed.
    assert paths.root is None


def test_explicit_arguments_beat_environment(monkeypatch, tmp_path):
    env_dir = tmp_path / "env"
    env_dir.mkdir()
    (env_dir / "init-db.sql").write_text(BOOTSTRAP_SQL, encoding="utf-8")
    (env_dir / "migrations").mkdir()
    monkeypatch.setenv(migrations._INIT_DB_SQL_ENV, str(env_dir / "init-db.sql"))
    monkeypatch.setenv(migrations._MIGRATIONS_DIR_ENV, str(env_dir / "migrations"))

    arg_dir = tmp_path / "args"
    arg_dir.mkdir()
    arg_sql = arg_dir / "init-db.sql"
    arg_sql.write_text(BOOTSTRAP_SQL, encoding="utf-8")
    arg_migrations = arg_dir / "migrations"
    arg_migrations.mkdir()

    paths = resolve_migration_paths(
        init_db_sql=arg_sql, migrations_dir=arg_migrations
    )

    assert paths.init_db_sql == arg_sql
    assert paths.migrations_dir == arg_migrations


# ---------------------------------------------------------------------------
# Actionable failures
# ---------------------------------------------------------------------------


def test_missing_bootstrap_sql_is_actionable(repository_layout):
    root, _ = repository_layout
    (root / "scripts" / "init-db.sql").unlink()

    with pytest.raises(FileNotFoundError) as excinfo:
        resolve_migration_paths()

    message = str(excinfo.value)
    assert str(root / "scripts" / "init-db.sql") in message
    assert migrations._INIT_DB_SQL_ENV in message
    assert "scripts/init-db.sql" in message


def test_missing_migrations_dir_is_actionable(repository_layout):
    root, _ = repository_layout
    shutil.rmtree(root / "apps" / "agent-service" / "migrations")

    with pytest.raises(FileNotFoundError) as excinfo:
        resolve_migration_paths()

    message = str(excinfo.value)
    assert migrations._MIGRATIONS_DIR_ENV in message
    assert "apps/agent-service/migrations" in message


def test_undiscoverable_layout_lists_searched_candidates(tmp_path, monkeypatch):
    module_file = tmp_path / "isolated" / "app" / "migrations.py"
    module_file.parent.mkdir(parents=True)
    module_file.write_text("# placeholder\n", encoding="utf-8")
    monkeypatch.setattr(migrations, "_MODULE_FILE", module_file)

    with pytest.raises(FileNotFoundError) as excinfo:
        resolve_migration_paths()

    message = str(excinfo.value)
    assert migrations._INIT_DB_SQL_ENV in message
    assert migrations._MIGRATIONS_DIR_ENV in message
    assert "Searched:" in message
    assert str(tmp_path) in message


# ---------------------------------------------------------------------------
# Runner behaviour: ordering, locking, idempotency (no database)
# ---------------------------------------------------------------------------


class _FakeCursor:
    def __init__(self, rows: list[tuple[str, ...]] | None = None) -> None:
        self._rows = rows or []

    def fetchall(self) -> list[tuple[str, ...]]:
        return self._rows


class _FakeTransaction:
    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> Literal[False]:
        return False


class _FakeConnCtx:
    def __init__(self, conn: _FakeConn) -> None:
        self._conn = conn

    def __enter__(self) -> _FakeConn:
        return self._conn

    def __exit__(self, *exc_info: object) -> Literal[False]:
        return False


class _FakeConn:
    """Records every statement; answers the two queries the runner reads."""

    def __init__(self, applied: tuple[str, ...] = ()) -> None:
        self.calls: list[tuple[str, object]] = []
        self._applied = applied

    def execute(self, query: str, params: object = None, prepare: object = None):
        text = " ".join(str(query).split())

        if "pg_advisory_xact_lock" in text:
            self.calls.append(("lock", params))
            return _FakeCursor()
        if text.startswith("CREATE TABLE IF NOT EXISTS schema_migrations"):
            self.calls.append(("schema_migrations", None))
            return _FakeCursor()
        if text.startswith("SELECT version FROM schema_migrations"):
            self.calls.append(("select_applied", None))
            return _FakeCursor([(version,) for version in self._applied])
        if text.startswith("INSERT INTO schema_migrations"):
            self.calls.append(("insert_applied", params))
            return _FakeCursor()

        self.calls.append(("sql", text))
        return _FakeCursor()

    def transaction(self) -> _FakeTransaction:
        return _FakeTransaction()


class _FakePool:
    def __init__(self, conn: _FakeConn) -> None:
        self._conn = conn

    def connection(self) -> _FakeConnCtx:
        return _FakeConnCtx(self._conn)


def _paths_for(root: Path) -> MigrationPaths:
    return MigrationPaths(
        root=root,
        init_db_sql=root / "scripts" / "init-db.sql",
        migrations_dir=root / "apps" / "agent-service" / "migrations",
    )


def test_run_migrations_locks_bootstraps_then_applies_in_order(repository_layout):
    root, _ = repository_layout
    migrations_dir = root / "apps" / "agent-service" / "migrations"
    (migrations_dir / "002_second_change.sql").write_text(
        "-- second\nSELECT 2;\n", encoding="utf-8"
    )
    (migrations_dir / "010_tenth_change.sql").write_text(
        "-- tenth\nSELECT 10;\n", encoding="utf-8"
    )

    conn = _FakeConn()
    run_migrations(_FakePool(conn), paths=_paths_for(root))

    kinds = [kind for kind, _ in conn.calls]
    assert kinds == [
        "lock",
        "sql",  # init-db.sql bootstrap
        "schema_migrations",
        "select_applied",
        "sql",  # 001
        "insert_applied",
        "sql",  # 002
        "insert_applied",
        "sql",  # 010
        "insert_applied",
    ]
    assert conn.calls[0][1] == (migrations._MIGRATION_LOCK_ID,)
    assert conn.calls[1][1] == " ".join(BOOTSTRAP_SQL.split())
    assert conn.calls[4][1] == " ".join(MIGRATION_SQL.split())
    assert [conn.calls[i][1] for i in (5, 7, 9)] == [
        ("001", "auth_and_authorization"),
        ("002", "second_change"),
        ("010", "tenth_change"),
    ]


def test_run_migrations_skips_already_applied_versions(repository_layout):
    root, _ = repository_layout
    conn = _FakeConn(applied=("001",))

    run_migrations(_FakePool(conn), paths=_paths_for(root))

    kinds = [kind for kind, _ in conn.calls]
    assert kinds == ["lock", "sql", "schema_migrations", "select_applied"]
    assert ("insert_applied", ("001", "auth_and_authorization")) not in conn.calls


def test_run_migrations_rejects_missing_artefacts_before_any_sql(
    repository_layout,
):
    root, _ = repository_layout
    (root / "scripts" / "init-db.sql").unlink()
    conn = _FakeConn()

    with pytest.raises(FileNotFoundError):
        run_migrations(_FakePool(conn), paths=_paths_for(root))

    assert conn.calls == []


def test_migration_lock_id_is_stable():
    """Replica startup serialization depends on this exact value."""
    assert migrations._MIGRATION_LOCK_ID == 734921001
