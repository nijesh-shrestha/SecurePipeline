# Build context is the repository root (see .github/workflows/ci.yml):
#   docker build -f apps/agent-service/Dockerfile -t securepipeline/agent-service .
#
# --------------------------------
# Builder: assemble Python runtime + deps into a venv so it's portable
# across users. (`pip install --user` would land deps under /root/.local,
# which a non-root runner can't import.)
# --------------------------------
FROM python:3.11-slim AS builder

RUN python -m venv /opt/venv

ENV PATH="/opt/venv/bin:$PATH"
WORKDIR /app

COPY apps/agent-service/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# --------------------------------
# Runner: minimal runtime image
# --------------------------------
FROM python:3.11-slim AS runner

WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/opt/venv/bin:$PATH"

# Healthcheck tooling (compose/helm readiness probes use wget/http)
RUN apt-get update \
    && apt-get install -y --no-install-recommends wget \
    && rm -rf /var/lib/apt/lists/*

# Non-root user per least-privilege
RUN addgroup --system --gid 10001 python \
    && adduser --system --uid 10001 --ingroup python pythonuser

COPY --from=builder /opt/venv /opt/venv
COPY apps/agent-service/app ./app
# Migration runner artefacts, resolved relative to the image root (/app).
COPY scripts/init-db.sql ./scripts/init-db.sql
COPY apps/agent-service/migrations ./apps/agent-service/migrations

USER pythonuser
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD wget --quiet --tries=1 --spider http://127.0.0.1:8000/healthz || exit 1
CMD ["python", "-m", "app.main"]
