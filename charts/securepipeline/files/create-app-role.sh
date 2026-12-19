#!/bin/sh
#
# Runtime-role and extension provisioning for the SecurePipeline PostgreSQL
# database.
#
# Runs exactly once per release as the Helm hook Job
# "<release>-postgres-bootstrap" (templates/postgres-bootstrap-job.yaml), and in
# docker-compose as "postgres-role-init". It is the ONLY workload besides the
# PostgreSQL server itself that receives the superuser credential: application
# and migration pods use the restricted "securepipeline_app" /
# "securepipeline_migrator" roles and never see POSTGRES_PASSWORD.
#
# Idempotent and safe to run concurrently (advisory lock). Requires:
#   PGHOST / PGPORT / POSTGRES_USER / PGPASSWORD / POSTGRES_DB
#   POSTGRES_APP_USER / POSTGRES_APP_PASSWORD
#   POSTGRES_MIGRATION_USER / POSTGRES_MIGRATION_PASSWORD
#
# Provisioning steps:
#   1. wait for PostgreSQL, checking an authenticated connection with psql
#      (bounded by BOOTSTRAP_WAIT_SECONDS)
#   2. create the extensions that need superuser rights: "vector" is NOT a
#      trusted extension, so the restricted migration role cannot create it and
#      must find it already present
#   3. create/refresh both NOLOGIN-escalation roles (NOSUPERUSER, NOCREATEDB,
#      NOCREATEROLE, NOREPLICATION, NOBYPASSRLS)
#   4. hand schema ownership and default privileges to the migration role, and
#      grant the application role read/write access only
#   5. verify the outcome and fail loudly if a role ended up over-privileged
(
  set -eu

  : "${POSTGRES_APP_USER:?POSTGRES_APP_USER must be set}"
  : "${POSTGRES_APP_PASSWORD:?POSTGRES_APP_PASSWORD must be set}"
  : "${POSTGRES_MIGRATION_USER:?POSTGRES_MIGRATION_USER must be set}"
  : "${POSTGRES_MIGRATION_PASSWORD:?POSTGRES_MIGRATION_PASSWORD must be set}"
  : "${POSTGRES_USER:?POSTGRES_USER must be set}"
  : "${POSTGRES_DB:?POSTGRES_DB must be set}"

  export PGCONNECT_TIMEOUT="${PGCONNECT_TIMEOUT:-5}"
  wait_seconds="${BOOTSTRAP_WAIT_SECONDS:-120}"
  retry_interval="${BOOTSTRAP_RETRY_SECONDS:-2}"
  elapsed=0
  last_error=""

  # pg_isready only proves the server accepts probes; it does not authenticate.
  # Use an authenticated SELECT 1 so a wrong superuser password is detected here
  # instead of after the readiness wait when the provisioning psql runs.
  ready=0
  while [ "$elapsed" -lt "$wait_seconds" ]; do
    if auth_error=$(psql --no-psqlrc --quiet --tuples-only --no-align \
      --host="${PGHOST:-localhost}" \
      --port="${PGPORT:-5432}" \
      --username="$POSTGRES_USER" \
      --dbname="$POSTGRES_DB" \
      --command='SELECT 1' 2>&1 >/dev/null); then
      ready=1
      break
    fi
    last_error="${auth_error:-connection failed}"
    case "$last_error" in
      *"authentication failed"*)
        echo "PostgreSQL rejected authentication at ${PGHOST:-localhost}:${PGPORT:-5432}: ${last_error}" >&2
        exit 1
        ;;
    esac
    echo "Waiting for PostgreSQL at ${PGHOST:-localhost}:${PGPORT:-5432} (${elapsed}s/${wait_seconds}s): ${last_error}" >&2
    sleep "$retry_interval"
    elapsed=$((elapsed + retry_interval))
  done

  if [ "$ready" -ne 1 ]; then
    echo "PostgreSQL did not become ready or accept the configured credentials within ${wait_seconds}s (last error: ${last_error:-none}); refusing to provision runtime roles." >&2
    exit 1
  fi

  # The advisory lock serialises concurrent bootstrap Jobs (e.g. two Helm
  # releases racing) so CREATE ROLE / ALTER OWNER cannot deadlock or interleave.
  # lock_timeout bounds the wait instead of hanging forever.
  psql --no-psqlrc --set ON_ERROR_STOP=1 --quiet \
    --host="${PGHOST:-localhost}" \
    --port="${PGPORT:-5432}" \
    --username="$POSTGRES_USER" \
    --dbname="$POSTGRES_DB" <<'SQL'
\getenv app_user POSTGRES_APP_USER
\getenv app_password POSTGRES_APP_PASSWORD
\getenv migration_user POSTGRES_MIGRATION_USER
\getenv migration_password POSTGRES_MIGRATION_PASSWORD

\set ON_ERROR_STOP 1
SET lock_timeout = '60s';
SET statement_timeout = '120s';

-- Serialise provisioning across concurrent Job executions.
SELECT pg_advisory_lock(734921002);

-- 1. Extensions. "vector" (pgvector) is not trusted, so only a superuser can
--    install it; doing it here keeps the migration role non-superuser.
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
CREATE EXTENSION IF NOT EXISTS vector;

-- 2. Roles. Never superuser, never able to create databases/roles, no
--    replication, no BYPASSRLS. Passwords are re-applied so a rotated secret
--    takes effect on the next release.
SELECT format(
    'CREATE ROLE %I WITH LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS',
    :'app_user',
    :'app_password'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'app_user')
\gexec

SELECT format(
    'ALTER ROLE %I WITH LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS',
    :'app_user',
    :'app_password'
)
\gexec

SELECT format(
    'CREATE ROLE %I WITH LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS',
    :'migration_user',
    :'migration_password'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'migration_user')
\gexec

SELECT format(
    'ALTER ROLE %I WITH LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS',
    :'migration_user',
    :'migration_password'
)
\gexec

-- 3. Database-level privileges. PUBLIC loses CREATE/TEMPORARY; the application
--    role may only connect, the migration role may also create objects.
SELECT format('REVOKE CREATE, TEMPORARY ON DATABASE %I FROM PUBLIC', current_database())
\gexec
SELECT format('GRANT CONNECT ON DATABASE %I TO %I', current_database(), :'app_user')
\gexec
SELECT format('GRANT CONNECT, CREATE ON DATABASE %I TO %I', current_database(), :'migration_user')
\gexec
SELECT format('REVOKE CREATE, TEMPORARY ON DATABASE %I FROM %I', current_database(), :'app_user')
\gexec

-- 4. Schema ownership: the migration role owns "public" so it can add/alter
--    objects without superuser help; the application role only reads/writes.
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
SELECT format('ALTER SCHEMA public OWNER TO %I', :'migration_user')
\gexec

SELECT format('ALTER TABLE %I.%I OWNER TO %I', schemaname, tablename, :'migration_user')
FROM pg_tables
WHERE schemaname = 'public'
\gexec

SELECT format('ALTER SEQUENCE %I.%I OWNER TO %I', n.nspname, c.relname, :'migration_user')
FROM pg_class AS c
JOIN pg_namespace AS n ON n.oid = c.relnamespace
WHERE n.nspname = 'public'
  AND c.relkind = 'S'
\gexec

SELECT format('GRANT USAGE ON SCHEMA public TO %I', :'app_user')
\gexec

SELECT format(
    'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO %I',
    :'app_user'
)
\gexec

SELECT format(
    'GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public TO %I',
    :'app_user'
)
\gexec

-- Default privileges cover objects created by future migrations.
SELECT format(
    'ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO %I',
    :'migration_user',
    :'app_user'
)
\gexec

SELECT format(
    'ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO %I',
    :'migration_user',
    :'app_user'
)
\gexec

-- 5. Verify. Any over-privileged role aborts the release instead of silently
--    leaving a superuser-adjacent runtime account behind.
SELECT count(*) AS over_privileged_roles
FROM pg_roles
WHERE rolname IN (:'app_user', :'migration_user')
  AND (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)
\gset

\if :over_privileged_roles
DO $verify$
BEGIN
    RAISE EXCEPTION 'a runtime role has unexpected privileges (super/createdb/createrole/replication/bypassrls)';
END
$verify$;
\endif

SELECT pg_advisory_unlock(734921002);
SQL

  echo "Runtime roles and extensions are provisioned."
)
