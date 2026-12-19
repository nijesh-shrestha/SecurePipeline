"""Integration tests against a real PostgreSQL + pgvector server.

These tests exercise the production provisioning path end to end:

* ``charts/securepipeline/files/create-app-role.sh`` runs exactly as the
  Kubernetes bootstrap Job runs it (superuser, real script);
* the restricted application and migration roles are then used the way the
  running platform uses them;
* ``app.migrations.run_migrations`` applies the real migrations as the
  non-superuser migration role, twice, to prove idempotency.

They need a reachable superuser account and are skipped otherwise:

    export SECUREPIPELINE_TEST_SUPERUSER_URL=postgresql://postgres:pw@127.0.0.1:55432/postgres

Each run creates (and drops) its own throwaway database and uniquely named
roles, so it is safe to point at a shared test server but never at production.
"""

from __future__ import annotations

import os
import subprocess
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import psycopg
import pytest
from psycopg import conninfo as pg_conninfo
from psycopg_pool import ConnectionPool

from app.migrations import resolve_migration_paths, run_migrations

REPO_ROOT = Path(__file__).resolve().parents[4]
PROVISION_SCRIPT = (
    REPO_ROOT / "charts" / "securepipeline" / "files" / "create-app-role.sh"
)

SUPERUSER_DSN = os.getenv("SECUREPIPELINE_TEST_SUPERUSER_URL")

pytestmark = pytest.mark.skipif(
    not SUPERUSER_DSN,
    reason="SECUREPIPELINE_TEST_SUPERUSER_URL is not set (no test PostgreSQL)",
)

@dataclass(frozen=True)
class Provisioned:
    """Throwaway database plus the environment used to provision its roles."""

    database: str
    env: dict[str, str]


_RUN_ID = uuid.uuid4().hex[:8]
APP_USER = f"sp_it_app_{_RUN_ID}"
MIGRATION_USER = f"sp_it_migrator_{_RUN_ID}"
APP_PASSWORD = f"app-{uuid.uuid4().hex}"
MIGRATION_PASSWORD = f"migrator-{uuid.uuid4().hex}"
ROTATED_APP_PASSWORD = f"app-rotated-{uuid.uuid4().hex}"


def _dsn(user: str, password: str, dbname: str) -> str:
    base = pg_conninfo.conninfo_to_dict(str(SUPERUSER_DSN))
    base.update(user=user, password=password, dbname=dbname)
    base.pop("options", None)
    return pg_conninfo.make_conninfo(**{key: str(value) for key, value in base.items()})


@pytest.fixture(scope="module")
def provisioned() -> Iterator[Provisioned]:
    database = f"sp_it_{_RUN_ID}"
    superuser = pg_conninfo.conninfo_to_dict(str(SUPERUSER_DSN))

    with psycopg.connect(str(SUPERUSER_DSN), autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{database}"')

    env = {
        **os.environ,
        "PGHOST": str(superuser.get("host") or "localhost"),
        "PGPORT": str(superuser.get("port") or 5432),
        "POSTGRES_USER": str(superuser.get("user") or "postgres"),
        "PGPASSWORD": str(superuser.get("password") or ""),
        "POSTGRES_DB": database,
        "POSTGRES_APP_USER": APP_USER,
        "POSTGRES_APP_PASSWORD": APP_PASSWORD,
        "POSTGRES_MIGRATION_USER": MIGRATION_USER,
        "POSTGRES_MIGRATION_PASSWORD": MIGRATION_PASSWORD,
        "BOOTSTRAP_WAIT_SECONDS": "30",
        "BOOTSTRAP_RETRY_SECONDS": "1",
    }

    state = Provisioned(database=database, env=env)

    try:
        _run_provision_script(env)
        yield state
    finally:
        with psycopg.connect(str(SUPERUSER_DSN), autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{database}" WITH (FORCE)')
            for role in (APP_USER, MIGRATION_USER):
                admin.execute(f'DROP ROLE IF EXISTS "{role}"')


def _run_provision_script(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["sh", str(PROVISION_SCRIPT)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, (
        "create-app-role.sh failed\n"
        f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"
    )
    return result


def _role_flags(role: str) -> dict[str, bool]:
    with psycopg.connect(str(SUPERUSER_DSN), autocommit=True) as admin:
        row = admin.execute(
            "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, "
            "rolbypassrls, rolcanlogin FROM pg_roles WHERE rolname = %s",
            (role,),
        ).fetchone()
    assert row is not None, f"role {role} was not created"
    keys = (
        "rolsuper",
        "rolcreatedb",
        "rolcreaterole",
        "rolreplication",
        "rolbypassrls",
        "rolcanlogin",
    )
    return dict(zip(keys, row, strict=True))


@pytest.mark.parametrize("role", ["app", "migration"])
def test_runtime_roles_are_restricted(provisioned: Provisioned, role: str) -> None:
    name = APP_USER if role == "app" else MIGRATION_USER

    flags = _role_flags(name)

    assert flags["rolcanlogin"] is True
    assert flags["rolsuper"] is False
    assert flags["rolcreatedb"] is False
    assert flags["rolcreaterole"] is False
    assert flags["rolreplication"] is False
    assert flags["rolbypassrls"] is False


def test_vector_extension_is_provisioned_by_the_superuser(
    provisioned: Provisioned,
) -> None:
    database = provisioned.database

    with psycopg.connect(_dsn(APP_USER, APP_PASSWORD, database)) as conn:
        installed = conn.execute(
            "SELECT extversion FROM pg_extension WHERE extname = 'vector'"
        ).fetchone()

    assert installed is not None, "the vector extension must exist before migrations"


def test_migration_role_cannot_escalate(provisioned: Provisioned) -> None:
    database = provisioned.database

    with psycopg.connect(
        _dsn(MIGRATION_USER, MIGRATION_PASSWORD, database), autocommit=True
    ) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("CREATE ROLE sp_should_not_exist")

        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(f'ALTER ROLE "{MIGRATION_USER}" WITH SUPERUSER')

        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("CREATE DATABASE sp_should_not_exist")

        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT rolpassword FROM pg_authid")


def test_vector_extension_requires_superuser() -> None:
    """pgvector is not a "trusted" extension, so only the bootstrap Job can add it.

    This is the concrete reason role provisioning lives in a superuser Job and
    migrations run as a restricted role: the migration role can create trusted
    extensions but not ``vector``.
    """
    database = f"sp_it_ext_{uuid.uuid4().hex[:8]}"

    with psycopg.connect(str(SUPERUSER_DSN), autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{database}"')
        admin.execute(
            f'GRANT CONNECT, CREATE ON DATABASE "{database}" TO "{MIGRATION_USER}"'
        )

    try:
        with psycopg.connect(
            _dsn(MIGRATION_USER, MIGRATION_PASSWORD, database), autocommit=True
        ) as conn:
            # Trusted extension: allowed for a schema owner.
            conn.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")

            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
    finally:
        with psycopg.connect(str(SUPERUSER_DSN), autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{database}" WITH (FORCE)')


def test_application_role_is_limited_to_data_access(
    provisioned: Provisioned,
) -> None:
    database = provisioned.database

    with psycopg.connect(
        _dsn(MIGRATION_USER, MIGRATION_PASSWORD, database), autocommit=True
    ) as migrator:
        migrator.execute("DROP TABLE IF EXISTS sp_it_probe")
        migrator.execute(
            "CREATE TABLE sp_it_probe (id serial PRIMARY KEY, payload text, "
            "embedding vector(3))"
        )
        migrator.execute(
            "INSERT INTO sp_it_probe (payload, embedding) VALUES ('seeded', '[1,2,3]')"
        )

    with psycopg.connect(_dsn(APP_USER, APP_PASSWORD, database)) as app:
        # Default privileges granted to the application role must cover tables
        # created afterwards by the migration role.
        assert app.execute("SELECT payload FROM sp_it_probe").fetchall() == [
            ("seeded",)
        ]
        app.execute(
            "INSERT INTO sp_it_probe (payload) VALUES ('from-app') "
            "RETURNING payload"
        )
        app.execute("UPDATE sp_it_probe SET payload = 'updated' WHERE id = 1")
        app.execute("DELETE FROM sp_it_probe WHERE payload = 'from-app'")
        app.commit()

    with psycopg.connect(
        _dsn(APP_USER, APP_PASSWORD, database), autocommit=True
    ) as app:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            app.execute("CREATE TABLE sp_it_should_not_exist (id int)")

        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            app.execute("CREATE ROLE sp_escalation_attempt")

    with psycopg.connect(
        _dsn(MIGRATION_USER, MIGRATION_PASSWORD, database), autocommit=True
    ) as migrator:
        migrator.execute("DROP TABLE IF EXISTS sp_it_probe")


def test_migrations_apply_as_the_restricted_role_and_are_idempotent(
    provisioned: Provisioned,
) -> None:
    database = provisioned.database
    paths = resolve_migration_paths(root=REPO_ROOT)

    with ConnectionPool(
        conninfo=_dsn(MIGRATION_USER, MIGRATION_PASSWORD, database),
        min_size=1,
        max_size=2,
        open=True,
        timeout=10,
    ) as pool:
        run_migrations(pool=pool, paths=paths)
        run_migrations(pool=pool, paths=paths)

        with pool.connection() as conn:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
                ).fetchall()
            }
            versions = [
                row[0]
                for row in conn.execute(
                    "SELECT version FROM schema_migrations ORDER BY version"
                ).fetchall()
            ]

    assert {"repositories", "security_rules", "review_reports"} <= tables
    assert "001" in versions
    assert len(versions) == len(set(versions)), "migrations must not re-apply"

    # The application role must be able to use what the migration role created.
    with psycopg.connect(_dsn(APP_USER, APP_PASSWORD, database)) as app:
        assert app.execute("SELECT count(*) FROM security_rules").fetchone() == (0,)


def _superuser_dsn(database: str) -> str:
    base = pg_conninfo.conninfo_to_dict(str(SUPERUSER_DSN))
    base.update(dbname=database)
    base.pop("options", None)
    return pg_conninfo.make_conninfo(
        **{key: str(value) for key, value in base.items()}
    )


def _provisioning_state(database: str) -> dict[str, object]:
    with psycopg.connect(_superuser_dsn(database)) as conn:
        extensions = conn.execute(
            "SELECT extname, extversion FROM pg_extension ORDER BY 1"
        ).fetchall()
        roles = conn.execute(
            """
            SELECT rolname, rolsuper, rolcreatedb, rolcreaterole, rolreplication,
                   rolbypassrls, rolcanlogin
            FROM pg_roles
            WHERE rolname IN (%s, %s)
            ORDER BY 1
            """,
            (APP_USER, MIGRATION_USER),
        ).fetchall()
        public_owner = conn.execute(
            "SELECT pg_get_userbyid(nspowner) FROM pg_namespace "
            "WHERE nspname = 'public'"
        ).fetchone()
        tables = conn.execute(
            "SELECT tablename, tableowner FROM pg_tables "
            "WHERE schemaname = 'public' ORDER BY 1"
        ).fetchall()
        sequences = conn.execute(
            """
            SELECT c.relname, pg_get_userbyid(c.relowner)
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relkind = 'S'
            ORDER BY 1
            """
        ).fetchall()
        default_acl = conn.execute(
            """
            SELECT r.rolname, d.defaclobjtype::text, d.defaclacl::text
            FROM pg_default_acl d
            JOIN pg_roles r ON r.oid = d.defaclrole
            ORDER BY 1, 2, 3
            """
        ).fetchall()
    return {
        "extensions": extensions,
        "roles": roles,
        "public_owner": public_owner,
        "tables": tables,
        "sequences": sequences,
        "default_acl": default_acl,
    }


def _admin_roles(names: tuple[str, str]) -> list[str]:
    with psycopg.connect(str(SUPERUSER_DSN), autocommit=True) as admin:
        rows = admin.execute(
            "SELECT rolname FROM pg_roles WHERE rolname IN (%s, %s) ORDER BY 1",
            names,
        ).fetchall()
    return [row[0] for row in rows]


def test_provisioning_script_is_idempotent_and_rotates_passwords(
    provisioned: Provisioned,
) -> None:
    env = dict(provisioned.env)
    database = provisioned.database
    rotated = {**env, "POSTGRES_APP_PASSWORD": ROTATED_APP_PASSWORD}
    before = _provisioning_state(database)

    _run_provision_script(rotated)

    with psycopg.connect(_dsn(APP_USER, ROTATED_APP_PASSWORD, database)) as conn:
        assert conn.execute("SELECT 1").fetchone() == (1,)
    assert _provisioning_state(database) == before

    # Restore the original credential so the fixture state never depends on
    # test ordering.
    _run_provision_script(env)

    with psycopg.connect(_dsn(APP_USER, APP_PASSWORD, database)) as conn:
        assert conn.execute("SELECT 1").fetchone() == (1,)
    assert _provisioning_state(database) == before


def test_concurrent_provisioning_scripts_are_serialized_and_idempotent(
    provisioned: Provisioned,
) -> None:
    env = dict(provisioned.env)
    database = provisioned.database
    before = _provisioning_state(database)

    processes = [
        subprocess.Popen(
            ["sh", str(PROVISION_SCRIPT)],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(2)
    ]
    results = [process.communicate(timeout=60) for process in processes]

    for process, (stdout, stderr) in zip(processes, results, strict=True):
        assert process.returncode == 0, (
            f"concurrent bootstrap failed\n--- stdout ---\n{stdout}\n"
            f"--- stderr ---\n{stderr}"
        )
    assert _provisioning_state(database) == before


def test_provisioning_rejects_invalid_superuser_password_without_creating_roles() -> None:
    database = f"sp_it_authfail_{uuid.uuid4().hex[:8]}"
    app_user = f"sp_it_afapp_{uuid.uuid4().hex[:8]}"
    migration_user = f"sp_it_afmig_{uuid.uuid4().hex[:8]}"
    superuser = pg_conninfo.conninfo_to_dict(str(SUPERUSER_DSN))

    with psycopg.connect(str(SUPERUSER_DSN), autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{database}"')

    env = {
        **os.environ,
        "PGHOST": str(superuser.get("host") or "localhost"),
        "PGPORT": str(superuser.get("port") or 5432),
        "POSTGRES_USER": str(superuser.get("user") or "postgres"),
        "PGPASSWORD": f"definitely-wrong-{uuid.uuid4().hex}",
        "POSTGRES_DB": database,
        "POSTGRES_APP_USER": app_user,
        "POSTGRES_APP_PASSWORD": f"app-{uuid.uuid4().hex}",
        "POSTGRES_MIGRATION_USER": migration_user,
        "POSTGRES_MIGRATION_PASSWORD": f"migrator-{uuid.uuid4().hex}",
        "BOOTSTRAP_WAIT_SECONDS": "10",
        "BOOTSTRAP_RETRY_SECONDS": "1",
    }

    try:
        started = time.monotonic()
        result = subprocess.run(
            ["sh", str(PROVISION_SCRIPT)],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        elapsed = time.monotonic() - started

        assert result.returncode != 0
        assert "PostgreSQL rejected authentication" in result.stderr
        assert elapsed < 8, (
            "invalid credentials are a permanent configuration error and must "
            "not consume the whole readiness wait budget"
        )
        assert _admin_roles((app_user, migration_user)) == []
        with psycopg.connect(_superuser_dsn(database)) as conn:
            assert conn.execute(
                "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'"
            ).fetchone() == (0,)
    finally:
        with psycopg.connect(str(SUPERUSER_DSN), autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{database}" WITH (FORCE)')
            for role in (app_user, migration_user):
                admin.execute(f'DROP ROLE IF EXISTS "{role}"')


def test_provisioning_fails_cleanly_when_postgres_is_unreachable() -> None:
    app_user = f"sp_it_toapp_{uuid.uuid4().hex[:8]}"
    migration_user = f"sp_it_tomig_{uuid.uuid4().hex[:8]}"
    env = {
        **os.environ,
        "PGHOST": "127.0.0.1",
        "PGPORT": "1",
        "POSTGRES_USER": "devsecops",
        "PGPASSWORD": f"unused-{uuid.uuid4().hex}",
        "POSTGRES_DB": "devsecops_db",
        "POSTGRES_APP_USER": app_user,
        "POSTGRES_APP_PASSWORD": f"app-{uuid.uuid4().hex}",
        "POSTGRES_MIGRATION_USER": migration_user,
        "POSTGRES_MIGRATION_PASSWORD": f"migrator-{uuid.uuid4().hex}",
        "BOOTSTRAP_WAIT_SECONDS": "1",
        "BOOTSTRAP_RETRY_SECONDS": "1",
        "PGCONNECT_TIMEOUT": "1",
    }

    try:
        started = time.monotonic()
        result = subprocess.run(
            ["sh", str(PROVISION_SCRIPT)],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        elapsed = time.monotonic() - started

        assert result.returncode != 0
        assert (
            "did not become ready or accept the configured credentials within 1s"
            in result.stderr
        )
        assert "refusing to provision runtime roles" in result.stderr
        assert elapsed < 15, "the readiness wait must stay bounded by its budget"
        assert _admin_roles((app_user, migration_user)) == []
    finally:
        with psycopg.connect(str(SUPERUSER_DSN), autocommit=True) as admin:
            for role in (app_user, migration_user):
                admin.execute(f'DROP ROLE IF EXISTS "{role}"')
