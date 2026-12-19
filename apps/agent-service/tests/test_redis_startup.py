"""Redis startup retry and recovery tests for the agent service.

Covers bounded exponential backoff, delayed DNS resolution, Redis recovery,
retry exhaustion, and shutdown while a retry/backoff is in progress.
"""

from __future__ import annotations

import socket
import threading
import time
from typing import Any, Literal, Self

import pytest
import redis
from fastapi.testclient import TestClient

from app import main as main_module
from app import migrations as migrations_module
from app import redis_startup
from app.redis_startup import RedisRetryPolicy, wait_for_redis


class _FakeConn:
    def execute(self, statement: str, params: object = None) -> _FakeConn:
        return self

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, exc_type: object, exc: object, tb: object
    ) -> Literal[False]:
        return False


class _FakeConnectionCtx:
    def __enter__(self) -> _FakeConn:
        return _FakeConn()

    def __exit__(
        self, exc_type: object, exc: object, tb: object
    ) -> Literal[False]:
        return False


class _FakePool:
    def connection(self) -> _FakeConnectionCtx:
        return _FakeConnectionCtx()


class _FakeRedis:
    def __init__(self, healthy: bool = True) -> None:
        self.healthy = healthy
        self.ping_calls = 0
        self.closed = False
        self.ready_event = threading.Event()

    def ping(self) -> bool:
        self.ping_calls += 1
        if not self.healthy:
            raise redis.exceptions.ConnectionError("redis is still starting")
        self.ready_event.set()
        return True

    def close(self) -> None:
        self.closed = True


class _DelayedDnsRedis(_FakeRedis):
    def __init__(self, failures: int = 2) -> None:
        super().__init__(healthy=True)
        self._failures = failures

    def ping(self) -> bool:
        self.ping_calls += 1
        if self.ping_calls <= self._failures:
            raise socket.gaierror(-3, "Temporary failure in name resolution")
        self.ready_event.set()
        return True


class _AlwaysFailRedis(_FakeRedis):
    def __init__(self, error: Exception | None = None) -> None:
        super().__init__(healthy=False)
        self._error = error or redis.exceptions.ConnectionError("redis is down")

    def ping(self) -> bool:
        self.ping_calls += 1
        if self.healthy:
            self.ready_event.set()
            return True
        raise self._error


def _fast_policy(**overrides: Any) -> RedisRetryPolicy:
    values: dict[str, Any] = {
        "max_attempts": 4,
        "base_delay_seconds": 0.001,
        "max_delay_seconds": 0.004,
        "max_wait_seconds": 5.0,
    }
    values.update(overrides)
    return RedisRetryPolicy(**values)


def test_wait_for_redis_retries_temporary_connection_failures_and_backs_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    delays: list[float] = []
    monkeypatch.setattr(redis_startup.time, "sleep", delays.append)

    attempts = 0

    class _Client:
        def ping(self) -> bool:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise redis.exceptions.ConnectionError(
                    "Error -3 connecting to redis:6379. Temporary failure in name resolution."
                )
            if attempts == 2:
                raise redis.exceptions.TimeoutError("timed out connecting to redis")
            return True

    assert wait_for_redis(_Client(), policy=_fast_policy()) is True
    assert attempts == 3
    assert delays == [0.001, 0.002]


def test_wait_for_redis_retries_delayed_dns_resolution() -> None:
    client = _DelayedDnsRedis(failures=2)

    assert wait_for_redis(client, policy=_fast_policy(max_attempts=4)) is True
    assert client.ping_calls == 3


def test_wait_for_redis_exhausts_attempt_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    delays: list[float] = []
    monkeypatch.setattr(redis_startup.time, "sleep", delays.append)
    client = _AlwaysFailRedis()

    assert (
        wait_for_redis(
            client,
            policy=_fast_policy(
                max_attempts=3,
                base_delay_seconds=0.125,
                max_delay_seconds=0.25,
            ),
        )
        is False
    )
    assert client.ping_calls == 3
    assert delays == [0.125, 0.25]


def test_wait_for_redis_respects_total_wait_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    delays: list[float] = []
    monkeypatch.setattr(redis_startup.time, "sleep", delays.append)
    times = iter([100.0, 100.25, 101.0])
    monkeypatch.setattr(redis_startup.time, "monotonic", lambda: next(times))
    client = _AlwaysFailRedis()

    assert (
        wait_for_redis(
            client,
            policy=_fast_policy(
                max_attempts=100,
                base_delay_seconds=0.5,
                max_delay_seconds=10.0,
                max_wait_seconds=0.5,
            ),
        )
        is False
    )
    assert client.ping_calls == 2
    # First wait is capped to the remaining 0.25s; the deadline then expires.
    assert delays == [0.25]


def test_wait_for_redis_stops_promptly_on_shutdown_during_backoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(redis_startup.time, "sleep", sleeps.append)

    class _SignalingEvent(threading.Event):
        def wait(self, timeout: float | None = None) -> bool:
            self.set()
            return True

    client = _AlwaysFailRedis()
    stop_event = _SignalingEvent()

    assert (
        wait_for_redis(
            client,
            policy=_fast_policy(
                max_attempts=100,
                base_delay_seconds=10.0,
                max_delay_seconds=10.0,
                max_wait_seconds=100.0,
            ),
            stop_event=stop_event,
        )
        is False
    )
    assert client.ping_calls == 1
    assert sleeps == []


def test_wait_for_redis_does_not_attempt_after_stop_is_set() -> None:
    client = _AlwaysFailRedis()
    stop_event = threading.Event()
    stop_event.set()

    assert wait_for_redis(client, policy=_fast_policy(), stop_event=stop_event) is False
    assert client.ping_calls == 0


def test_wait_for_redis_fails_fast_on_permanent_auth_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(redis_startup.time, "sleep", sleeps.append)
    client = _AlwaysFailRedis(
        redis.exceptions.AuthenticationError("invalid username-password pair")
    )

    assert (
        wait_for_redis(
            client,
            policy=_fast_policy(max_attempts=10, base_delay_seconds=1.0),
        )
        is False
    )
    assert client.ping_calls == 1
    assert sleeps == []


def test_wait_for_redis_can_retry_client_construction_and_publish_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(redis_startup.time, "sleep", sleeps.append)
    factory_calls = 0
    good_client = _FakeRedis()

    def factory() -> Any:
        nonlocal factory_calls
        factory_calls += 1
        if factory_calls < 3:
            raise redis.exceptions.ConnectionError("DNS not ready")
        return good_client

    published: list[Any] = []

    assert (
        wait_for_redis(
            None,
            client_factory=factory,
            on_client=published.append,
            policy=_fast_policy(max_attempts=5),
        )
        is True
    )
    assert factory_calls == 3
    assert published == [good_client]
    assert sleeps == [0.001, 0.002]


@pytest.fixture
def lifespan_redis_test(
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, Any]:
    monkeypatch.setenv("ENVIRONMENT", "development")
    # Keep this suite independent of schema migrations (covered separately).
    monkeypatch.setattr(migrations_module, "run_migrations", lambda *a, **k: None)
    monkeypatch.setenv("START_WORKER", "0")
    monkeypatch.setenv("REDIS_STARTUP_MAX_ATTEMPTS", "3")
    monkeypatch.setenv("REDIS_RETRY_BASE_DELAY_SECONDS", "0.001")
    monkeypatch.setenv("REDIS_RETRY_MAX_DELAY_SECONDS", "0.002")
    monkeypatch.setenv("REDIS_STARTUP_WAIT_SECONDS", "5")

    pool = _FakePool()
    monkeypatch.setattr(main_module.db, "init_pool", lambda *a, **k: pool)
    monkeypatch.setattr(main_module.db, "close_pool", lambda: None)
    monkeypatch.setattr(main_module, "_db", None)
    monkeypatch.setattr(main_module, "_redis_client", None)
    monkeypatch.setattr(main_module, "_redis_startup_thread", None)
    monkeypatch.setattr(main_module, "_redis_startup_stop_event", None)
    monkeypatch.setattr(main_module, "_worker_thread", None)
    monkeypatch.setattr(main_module, "_worker_stop_event", None)
    return {"pool": pool}


def test_lifespan_keeps_liveness_up_and_readiness_down_when_redis_unavailable(
    lifespan_redis_test: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_redis = _AlwaysFailRedis()
    monkeypatch.setattr(main_module, "get_redis", lambda: fake_redis)

    with TestClient(main_module.app) as client:
        health = client.get("/healthz")
        ready = client.get("/readyz")

        assert health.status_code == 200
        assert health.json()["status"] == "ok"
        assert ready.status_code == 503
        assert ready.json()["checks"] == {"postgres": "up", "redis": "down"}

        startup_thread = main_module._redis_startup_thread
        assert startup_thread is not None
        startup_thread.join(timeout=1.0)
        assert not startup_thread.is_alive()

    assert fake_redis.closed is True
    assert main_module._redis_client is None


def test_lifespan_recovers_delayed_dns_without_restart(
    lifespan_redis_test: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("REDIS_STARTUP_MAX_ATTEMPTS", "5")
    fake_redis = _DelayedDnsRedis(failures=2)
    monkeypatch.setattr(main_module, "get_redis", lambda: fake_redis)

    with TestClient(main_module.app) as client:
        assert fake_redis.ready_event.wait(timeout=2.0)
        startup_thread = main_module._redis_startup_thread
        assert startup_thread is not None
        startup_thread.join(timeout=1.0)
        assert not startup_thread.is_alive()
        assert fake_redis.ping_calls >= 3

        ready = client.get("/readyz")
        assert ready.status_code == 200
        assert ready.json()["checks"] == {"postgres": "up", "redis": "up"}


def test_readiness_recovers_after_startup_retries_exhausted_without_restart(
    lifespan_redis_test: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("REDIS_STARTUP_MAX_ATTEMPTS", "2")
    fake_redis = _AlwaysFailRedis()
    monkeypatch.setattr(main_module, "get_redis", lambda: fake_redis)

    with TestClient(main_module.app) as client:
        startup_thread = main_module._redis_startup_thread
        assert startup_thread is not None
        startup_thread.join(timeout=1.0)
        assert not startup_thread.is_alive()
        assert fake_redis.ping_calls == 2

        assert client.get("/healthz").status_code == 200
        assert client.get("/readyz").status_code == 503

        # Redis becomes available after the bounded startup retries gave up;
        # readiness observes it on the next probe, with no pod restart.
        fake_redis.healthy = True
        ready = client.get("/readyz")
        assert ready.status_code == 200
        assert ready.json()["checks"] == {"postgres": "up", "redis": "up"}


def test_lifespan_shutdown_cancels_redis_backoff_promptly(
    lifespan_redis_test: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("REDIS_STARTUP_MAX_ATTEMPTS", "100")
    monkeypatch.setenv("REDIS_RETRY_BASE_DELAY_SECONDS", "10")
    monkeypatch.setenv("REDIS_RETRY_MAX_DELAY_SECONDS", "10")
    monkeypatch.setenv("REDIS_STARTUP_WAIT_SECONDS", "100")
    fake_redis = _AlwaysFailRedis()
    monkeypatch.setattr(main_module, "get_redis", lambda: fake_redis)

    with TestClient(main_module.app) as client:
        assert client.get("/healthz").status_code == 200
        startup_thread = main_module._redis_startup_thread
        assert startup_thread is not None
        assert startup_thread.is_alive()
        # Let the thread fail the first ping and enter its long backoff wait.
        time.sleep(0.05)
        assert startup_thread.is_alive()

    assert not startup_thread.is_alive()
    assert fake_redis.closed is True


def test_lifespan_recovers_when_initial_client_construction_fails(
    lifespan_redis_test: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("REDIS_STARTUP_MAX_ATTEMPTS", "5")
    fake_redis = _FakeRedis()
    factory_calls = 0

    def factory() -> _FakeRedis:
        nonlocal factory_calls
        factory_calls += 1
        if factory_calls == 1:
            raise redis.exceptions.ConnectionError("temporary Redis DNS failure")
        return fake_redis

    monkeypatch.setattr(main_module, "get_redis", factory)

    with TestClient(main_module.app) as client:
        deadline = time.monotonic() + 2.0
        while main_module._redis_client is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert factory_calls >= 2
        assert main_module._redis_client is fake_redis
        assert client.get("/readyz").status_code == 200
        assert client.get("/healthz").status_code == 200
