# SecurePipeline

**AI-assisted DevSecOps for pull requests** — an event-driven platform that reviews every PR for
security weaknesses, performance risks, and missing test coverage, then reports findings as GitHub
inline comments, a commit status, and a live dashboard.

SecurePipeline is a full-stack demonstration of backend engineering, distributed job processing,
application security, and LLM-agent orchestration. It is built as a monorepo with three services,
a pgvector-backed knowledge base of security rules, and a Redis queue/pub-sub backbone.

> **Status:** actively developed. The application is feature-complete for its current scope and the
> container/Kubernetes hardening work is done, but it is not yet a drop-in production product —
> see [Project status](#project-status).

---

## Table of contents

- [What it does](#what-it-does)
- [Architecture](#architecture)
- [Tech stack](#tech-stack)
- [Repository layout](#repository-layout)
- [Quick start](#quick-start-docker-compose)
- [Configuration](#configuration)
- [Running the services locally](#running-the-services-locally)
- [API surface](#api-surface)
- [Database and migrations](#database-and-migrations)
- [Security model](#security-model)
- [Testing](#testing)
- [Kubernetes deployment](#kubernetes-deployment)
- [CI/CD](#cicd)
- [Project status](#project-status)
- [Contributing](#contributing)
- [License](#license)

---

## What it does

1. **Receives a webhook.** When a pull request is opened or updated, GitHub delivers a signed
   webhook payload to the gateway. The signature is verified with HMAC before anything is queued.
2. **Queues the work.** The gateway enqueues a job on a Redis list and immediately returns `202`.
   Webhook delivery is never blocked by analysis.
3. **Reviews the change.** A worker in the agent service dequeues the job, fetches the diff through
   the GitHub App installation token, retrieves the most relevant security rules from pgvector by
   cosine similarity, and runs three specialised agents over the change.
4. **Reports the result.** Findings are posted back to GitHub as inline comments plus a commit
   status, persisted to PostgreSQL, and streamed to the dashboard over Socket.io as the agent tree
   executes.

Analysis domains:

| Agent | Looks for |
|---|---|
| `security_auditor` | injection, unsafe deserialisation, leaked secrets, authz gaps, dependency risk |
| `performance_analyst` | N+1 queries, unbounded loops/allocation, blocking calls in hot paths |
| `test_generator` | untested branches introduced by the diff, suggested test cases |

## Architecture

```
                    ┌──────────────────────────────┐
   GitHub  ─── PR ──►  Gateway  (Express)           │  HMAC verify → 202 Accepted
   webhook          │  port 4000                  │
                    └───────────┬──────────────────┘
                                │ LPUSH  pr:queue
                    ┌───────────▼──────────────────┐
                    │  Redis 7                     │
                    │  pr:queue · agent:events     │  ACL users: gateway / agent
                    └───────────┬──────────────────┘
                                │ BRPOP
                    ┌───────────▼──────────────────┐
                    │  Agent service (FastAPI)     │
                    │  ADK orchestrator            │
                    │  ├── security_auditor        │
                    │  ├── performance_analyst     │
                    │  └── test_generator          │
                    │  port 8000                   │
                    └───────────┬──────────────────┘
                                │ RAG query (pgvector)
                    ┌───────────▼──────────────────┐        ┌──────────────────┐
                    │  PostgreSQL 16 + pgvector    │        │  Gemini / Groq   │
                    │  security_rules · reports    │        │  embeddings + LLM│
                    └──────────────────────────────┘        └──────────────────┘
                                ▲
                                │ PUBLISH agent:events
                    ┌───────────┴──────────────────┐
                    │  Web dashboard (Next.js)     │  Socket.io live execution tree
                    │  port 3000                   │  diff viewer · report pages
                    └──────────────────────────────┘
```

The dashboard never talks to the agent service directly from the browser: `/api/proxy/*` forwards
requests server-side, and Socket.io streams events to authenticated sessions.

## Tech stack

| Layer | Choice |
|---|---|
| Gateway | TypeScript, Express, Socket.io, ioredis, Jest |
| Agent service | Python 3.11, FastAPI, Google ADK, Pydantic, psycopg 3 |
| Frontend | Next.js 15 (App Router), React 19, TanStack Query, Socket.io client, xterm.js, Recharts |
| Data | PostgreSQL 16 + pgvector, Redis 7 (queue, pub/sub, locks) |
| Auth | Argon2id password hashing, opaque session tokens stored in PostgreSQL, HttpOnly cookies |
| LLM | Google Gemini (embeddings + analysis) with Groq as an alternative provider |
| Packaging | pnpm workspaces, multi-stage Docker builds, Helm 3, Kubernetes |
| CI/CD | GitHub Actions (lint/test/build, Trivy, Gitleaks, SonarQube, E2E) |

## Repository layout

```
apps/
  gateway/           Express webhook receiver, queue producer, Socket.io bridge
  agent-service/     FastAPI worker, ADK orchestrator, three analysis agents, RAG
  web/               Next.js dashboard (5 sections + auth)
charts/securepipeline/   Helm chart (Deployments, StatefulSets, Jobs, bootstrap scripts)
k8s/                     Base manifests (namespace, ingress, secrets, network policies)
scripts/                 init-db.sql, security-rule seed with embeddings
docs/                    Product, architecture, schema, UI, and rotation documentation
```

## Quick start (Docker Compose)

**Prerequisites:** Docker with Compose v2. Nothing else — every service builds in its own image.

```bash
git clone git@github.com:nijesh-shrestha/SecurePipeline.git
cd SecurePipeline

cp .env.example .env
```

Fill in `.env`. Generate strong throwaway values for the database and Redis credentials rather than
typing them by hand:

```bash
# Linux / macOS
for v in POSTGRES_PASSWORD POSTGRES_APP_PASSWORD POSTGRES_MIGRATION_PASSWORD \
         REDIS_GATEWAY_PASSWORD REDIS_AGENT_PASSWORD GITHUB_WEBHOOK_SECRET; do
  echo "$v=$(openssl rand -hex 24)" >> .env
done
```

You still need to supply `GITHUB_APP_ID`, `GITHUB_APP_PRIVATE_KEY`, `GEMINI_API_KEY`, and
`RESEND_API_KEY` — see [Configuration](#configuration).

Start the stack:

```bash
docker compose up -d --build
docker compose ps
```

| Service | URL |
|---|---|
| Dashboard | http://localhost:3000 |
| Gateway | http://localhost:4000 |
| Agent service | http://localhost:8000 |
| PostgreSQL | `localhost:5433` (non-default port so it won't clash with a local server) |
| Redis | `localhost:16379` (likewise) |

On first boot the chain runs automatically: PostgreSQL starts → `postgres-role-init` creates the
extensions and the restricted `securepipeline_app` / `securepipeline_migrator` roles →
`agent-migrations` applies the schema → the gateway and agent start.

Seed the security-rule knowledge base (needs `GEMINI_API_KEY` for embeddings; run from the repo
root after `pnpm install`):

```bash
DATABASE_URL=postgresql://securepipeline_migrator:<password>@localhost:5433/devsecops_db \
GEMINI_API_KEY=<key> \
pnpm --filter @securepipeline/scripts run seed
```

Then point a GitHub App at `http://localhost:4000/api/v1/webhooks/github` (use a tunnel such as
`ngrok` or `cloudflared` — GitHub cannot reach `localhost`) and subscribe to pull-request events.

## Configuration

All variables are documented in [`.env.example`](.env.example). The essentials:

| Variable | Purpose |
|---|---|
| `POSTGRES_PASSWORD` | Superuser credential — used **only** by the one-time bootstrap step |
| `POSTGRES_APP_PASSWORD` | Password for the restricted runtime role `securepipeline_app` |
| `POSTGRES_MIGRATION_PASSWORD` | Password for the schema-owner role `securepipeline_migrator` |
| `DATABASE_URL` | Runtime connection string (must use the app role) |
| `REDIS_GATEWAY_PASSWORD` | Redis ACL password for the `gateway` user (queue producer) |
| `REDIS_AGENT_PASSWORD` | Redis ACL password for the `agent` user (consumer, locks, sessions) |
| `GITHUB_APP_ID` / `GITHUB_APP_PRIVATE_KEY` | GitHub App identity for installation tokens |
| `GITHUB_WEBHOOK_SECRET` | HMAC secret for webhook signature verification |
| `GEMINI_API_KEY` | Embeddings and analysis |
| `RESEND_API_KEY` / `EMAIL_FROM` | Transactional email for account verification |

The GitHub App needs the minimum permission set: repository **contents: read**, **metadata: read**,
**pull requests: read/write**, **commit statuses: write**. Subscribe to `pull_request` events.

## Running the services locally

**Prerequisites:** Node.js ≥ 20, pnpm 9.15+, Python 3.11, and running PostgreSQL + Redis (Compose is
the easiest way to get these: `docker compose up -d postgres redis`).

```bash
pnpm install
pnpm dev            # gateway + web in watch mode
```

Agent service:

```bash
cd apps/agent-service
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
python -m app.migrations        # apply schema
uvicorn app.main:app --reload --port 8000
```

## API surface

**Gateway** (webhook ingress + live events)

| Method | Path | Description |
|---|---|---|
| `POST` | `/api/v1/webhooks/github` | GitHub webhook receiver; verifies `X-Hub-Signature-256` with a constant-time compare, deduplicates replays, enqueues the job |
| `GET` | `/healthz` | Liveness — no dependencies touched |
| `GET` | `/readyz` | Readiness — `503` if Redis is unreachable |
| WS | Socket.io on path `/events` | Streams `PR_QUEUED`, `SECURITY_SCAN`, `COMMENTS_POSTED`, `COMPLETED`, … |

**Agent service**

| Method | Path | Description |
|---|---|---|
| `GET` | `/healthz` | Liveness — never depends on Postgres or Redis |
| `GET` | `/readyz` | Readiness — `503` with per-dependency state if either store is down |
| `GET` | `/api/v1/repositories` | Repositories known to the platform |
| `GET` | `/api/v1/reports` · `/api/v1/reports/{id}` | Review reports |
| `GET` | `/api/v1/rules` · `POST /api/v1/rules` | Security-rule knowledge base |
| `POST` | `/api/v1/rag/search` | Cosine-similarity rule lookup |
| `GET` | `/api/v1/settings` · `/api/v1/metrics` | Settings and dashboard counters |

All `/api/v1/*` routes require a valid session cookie; report and repository reads are scoped to the
authenticated user.

## Database and migrations

- `scripts/init-db.sql` — initial schema bootstrap.
- `apps/agent-service/migrations/` — ordered, forward-only SQL migrations tracked in `schema_migrations`.
- `python -m app.migrations` — the runner. It resolves its artefacts by walking up from the module
  file (never the working directory), applies each file inside a transaction under a
  `pg_advisory_xact_lock`, and records versions idempotently. `--wait-seconds` retries transient
  connection failures, which is what the Kubernetes init container uses while Postgres starts.

Migrations run as the **non-superuser** `securepipeline_migrator` role, which owns the `public`
schema. Extensions that require superuser rights (`vector` is not a *trusted* extension) are created
by the bootstrap step, not by migrations.

## Redis startup resilience

Redis startup is retried in a background thread with bounded exponential backoff, so a cold-start
DNS or connection failure does not block FastAPI startup or crash-loop the agent pod. `/healthz`
stays independent of Redis and Postgres; `/readyz` returns `503` while Redis is unavailable and
turns `200` once Redis answers, including after the startup retry budget is exhausted, without a pod
restart. Shutdown cancels any pending retry and closes the Redis client.

Tune the bounds with `REDIS_CONNECT_TIMEOUT_SECONDS`, `REDIS_SOCKET_TIMEOUT_SECONDS`,
`REDIS_STARTUP_MAX_ATTEMPTS`, `REDIS_RETRY_BASE_DELAY_SECONDS`, `REDIS_RETRY_MAX_DELAY_SECONDS`, and
`REDIS_STARTUP_WAIT_SECONDS` (see `.env.example`).

## Security model

The project treats its own plumbing as part of the product.

**Identity and data access**

- Three PostgreSQL roles with different jobs: a superuser used **once per deploy** for bootstrap,
  a migration role that owns the schema, and an application role limited to DML — verified by tests
  that assert the app role cannot `CREATE TABLE`, `CREATE ROLE`, or read `pg_authid`.
- Redis ACLs split by service. The `default` user is disabled; the gateway may push to `pr:queue` and
  publish events but cannot read keys, and the agent is confined to its own key patterns. No `CONFIG`,
  no `FLUSHALL`, no `KEYS`, no `ACL` for either.
- Dashboard auth uses Argon2id password hashing and opaque session tokens hashed at rest — not JWTs,
  so revocation is immediate.

**Ingress and egress**

- Webhook bodies are verified with HMAC-SHA256 in constant time before parsing, with a replay window.
- Kubernetes NetworkPolicies are default-deny in **both** directions. The agent may reach Redis,
  PostgreSQL, and public TCP/443 only — with `10/8`, `172.16/12`, `192.168/16`, `169.254/16`,
  `100.64/10`, and `127/8` excluded, so it cannot reach the cluster network or the cloud metadata
  endpoint.

**Workloads**

- Every container: non-root with explicit uid/gid, `allowPrivilegeEscalation: false`, all
  capabilities dropped, `seccompProfile: RuntimeDefault`, read-only root filesystem with a `/tmp`
  emptyDir, and resource requests/limits.
- One ServiceAccount per workload, `automountServiceAccountToken: false`, and no cluster-scoped RBAC
  anywhere in the chart.
- Start/liveness/readiness probes are separated: liveness never depends on a datastore, so a database
  blip cannot trigger a restart storm.

**Supply chain**

- Base images pinned by digest; datastore images pinned by tag **and** digest so a rebuild cannot
  silently shift versions.
- All GitHub Actions pinned to commit SHAs.
- Runtime images carry no package manager (no npm/yarn/corepack, no pip/setuptools/wheel), and no
  build tooling — that removes a large CVE surface and is verified by scanning the built images.
- Trivy (filesystem + images), Gitleaks, and SonarQube run in CI.

## Testing

```bash
# Gateway: lint, typecheck, unit + integration tests (Jest)
pnpm --filter @securepipeline/gateway run lint
pnpm --filter @securepipeline/gateway run typecheck
pnpm --filter @securepipeline/gateway run test

# Agent service: unit tests + lint
cd apps/agent-service
pytest
ruff check .

# Real PostgreSQL integration tests (role provisioning + migrations)
# Creates and drops its own throwaway database and roles.
SECUREPIPELINE_TEST_SUPERUSER_URL=postgresql://postgres:test@localhost:5432/postgres \
  pytest tests/integration/test_postgres_bootstrap.py -v
```

The PostgreSQL integration suite runs `charts/securepipeline/files/create-app-role.sh` exactly as the
Kubernetes bootstrap Job does, then asserts the roles' privileges, that `vector` is present, that the
migration role cannot escalate, and that migrations apply twice without effect.

```bash
# Rendering and policy checks
helm lint charts/securepipeline -f charts/securepipeline/values-prod.yaml
helm template securepipeline charts/securepipeline -n devsecops | kubeconform -strict -summary -
```

## Kubernetes deployment

The Helm chart lives in `charts/securepipeline`. Production values assume an **externally managed
Secret** — the chart refuses to render placeholder credentials in production.

```bash
kubectl create namespace devsecops

# Provide the Secret out-of-band (External Secrets, Sealed Secrets, Vault, ...)
kubectl -n devsecops create secret generic securepipeline-secrets \
  --from-env-file=prod.env

helm install securepipeline charts/securepipeline -n devsecops \
  -f charts/securepipeline/values-prod.yaml
```

On install and on every upgrade, a `post-install,post-upgrade` hook Job (`…-postgres-bootstrap`)
creates the required extensions and re-asserts the runtime roles from the Secret. It is the only
workload that receives the superuser credential. The Job's default budget (`waitSeconds: 120`,
`activeDeadlineSeconds: 240`, `retryIntervalSeconds: 2`) finishes inside Helm's default 5-minute
hook timeout, while the agent migration initContainer waits `agentService.migrations.waitSeconds`
(default 300) to cover the full bootstrap window. If you raise the bootstrap deadline, raise
`helm install/upgrade --timeout` and `agentService.migrations.waitSeconds` together. Before applying
network policies, make sure your ingress controller's namespace label matches the selector in
`k8s/networkpolicy.yaml`.

## CI/CD

| Workflow | Purpose |
|---|---|
| `ci.yml` | Lint, typecheck, unit tests, PostgreSQL role/migration integration tests, Helm lint + render, image builds |
| `trivy.yml` | Filesystem and image vulnerability scans |
| `gitleaks.yml` | Secret scanning |
| `sonarqube.yml` | Static analysis and coverage |
| `e2e.yml` | End-to-end workflow against a test repository |
| `cd.yml` | Build, push, and deploy |

## Project status

**Working:** webhook ingestion, queueing, orchestration, three analysis agents, RAG over the rule
base, report persistence, live dashboard streaming, all five dashboard sections, auth, migrations,
Docker Compose stack, Helm chart.

**Known gaps / next steps:**

- The agent image still reports high-severity CVEs in Debian base packages for which no fix has been
  published upstream. They are tracked rather than suppressed; recheck on each base-image refresh.
- The gateway has no outbound egress rule yet, which will matter if it starts calling the GitHub API
  directly.
- LLM cost and latency guardrails (token budgets, per-repository quotas) are not implemented.
- The web image is heavier than it needs to be; a slimmer runtime is planned.
- No license has been chosen yet.

## Contributing

Issues and pull requests are welcome. Please run the test suites and `git diff --check` before
opening a PR, and keep changes consistent with the surrounding code. Never commit real credentials —
`.env` files and `*.pem` keys are gitignored for a reason.

## License

No license has been declared for this repository yet. Until one is added, all rights are reserved and
the code should be treated as "source available, not open source". If you intend to accept
contributions or allow reuse, add a `LICENSE` file.
