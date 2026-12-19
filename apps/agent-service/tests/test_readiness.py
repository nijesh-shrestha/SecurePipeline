"""Readiness/liveness behaviour of the agent service.

These tests never touch PostgreSQL or Redis: the module-level dependency handles
are replaced with doubles so the HTTP contract can be asserted directly.
``TestClient`` is used *without* a context manager on purpose — that skips the
lifespan hooks (pool/Redis creation) and leaves the patched globals in place.
"""

from __future__ import annotations

from typing import Any, Literal, Self

import psycopg
import pytest
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError

from app import main as main_module


class _FakeConn:
    def __init__(self, error: Exception | None = None) -> None:
        self._error = error

    def execute(self, statement: str, params: object = None) -> _FakeConn:
        if self._error is not None:
            raise self._error
        return self

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, exc_type: object, exc: object, tb: object
    ) -> Literal[False]:
        return False


class _FakeConnectionCtx:
    def __init__(self, conn: _FakeConn) -> None:
        self._conn = conn

    def __enter__(self) -> _FakeConn:
        return self._conn

    def __exit__(
        self, exc_type: object, exc: object, tb: object
    ) -> Literal[False]:
        return False


class _FakePool:
    """Minimal psycopg_pool.ConnectionPool stand-in."""

    def __init__(self, error: Exception | None = None) -> None:
        self._conn = _FakeConn(error)

    def connection(self) -> _FakeConnectionCtx:
        return _FakeConnectionCtx(self._conn)


class _FakeRedis:
    def __init__(self, error: Exception | None = None) -> None:
        self._error = error

    def ping(self) -> bool:
        if self._error is not None:
            raise self._error
        return True


@pytest.fixture
def client() -> TestClient:
    return TestClient(main_module.app)


@pytest.fixture(autouse=True)
def _reset_dependency_globals(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start every test with no live dependencies configured."""
    monkeypatch.setattr(main_module, "_db", None)
    monkeypatch.setattr(main_module, "_redis_client", None)


def test_liveness_never_depends_on_database_or_redis(client: TestClient) -> None:
    response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_readiness_is_503_when_no_dependencies_are_initialised(
    client: TestClient,
) -> None:
    response = client.get("/readyz")

    assert response.status_code == 503
    assert response.json()["status"] == "error"
    assert response.json()["checks"] == {"postgres": "down", "redis": "down"}


def test_readiness_is_503_when_postgres_is_unreachable(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        main_module,
        "_db",
        _FakePool(psycopg.OperationalError("connection refused")),
    )
    monkeypatch.setattr(main_module, "_redis_client", _FakeRedis())

    response = client.get("/readyz")

    assert response.status_code == 503
    assert response.json()["checks"] == {"postgres": "down", "redis": "up"}


def test_readiness_is_503_when_redis_is_unreachable(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main_module, "_db", _FakePool())
    monkeypatch.setattr(
        main_module,
        "_redis_client",
        _FakeRedis(RedisConnectionError("redis is down")),
    )

    response = client.get("/readyz")

    assert response.status_code == 503
    assert response.json()["checks"] == {"postgres": "up", "redis": "down"}


def test_readiness_is_200_when_both_dependencies_answer(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main_module, "_db", _FakePool())
    monkeypatch.setattr(main_module, "_redis_client", _FakeRedis())

    response = client.get("/readyz")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "service": "securepipeline-agent-service",
        "checks": {"postgres": "up", "redis": "up"},
    }


def test_readiness_does_not_leak_connection_details(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "postgresql://user:sup3r-secret@postgres:5432/db"
    monkeypatch.setattr(
        main_module, "_db", _FakePool(psycopg.OperationalError(secret))
    )
    monkeypatch.setattr(main_module, "_redis_client", _FakeRedis())

    body: dict[str, Any] = client.get("/readyz").json()

    assert secret not in str(body)
    assert "sup3r-secret" not in str(body)
