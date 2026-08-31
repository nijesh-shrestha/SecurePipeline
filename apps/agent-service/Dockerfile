# Agent Service Dockerfile
FROM python:3.11-slim AS builder
WORKDIR /app
RUN pip install poetry
COPY pyproject.toml poetry.lock ./
RUN poetry config virtualenvs.create false && poetry install --no-dev

COPY . .

FROM python:3.11-slim AS runner
WORKDIR /app
ENV PYTHONUNBUFFERED=1
RUN addgroup --system --gid 1001 python && \
    adduser --system --uid 1001 pythonuser
COPY --from=builder /app /app
USER pythonuser
EXPOSE 8000
CMD ["python", "-m", "app.main"]
