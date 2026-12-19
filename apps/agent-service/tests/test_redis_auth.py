from unittest.mock import patch

from app.queue import get_redis


def test_get_redis_uses_service_acl_credentials(monkeypatch):
    monkeypatch.setenv("REDIS_URL", "redis://redis:6379/0")
    monkeypatch.setenv("REDIS_USERNAME", "agent")
    monkeypatch.setenv("REDIS_PASSWORD", "test-agent-password")

    with patch("app.queue.redis.Redis.from_url") as from_url:
        get_redis()

    from_url.assert_called_once_with(
        "redis://redis:6379/0",
        username="agent",
        password="test-agent-password",
        decode_responses=True,
        socket_connect_timeout=2.0,
        socket_timeout=15.0,
    )


def test_get_redis_uses_bounded_timeout_overrides(monkeypatch):
    monkeypatch.setenv("REDIS_URL", "redis://redis:6379/0")
    monkeypatch.setenv("REDIS_CONNECT_TIMEOUT_SECONDS", "1.5")
    monkeypatch.setenv("REDIS_SOCKET_TIMEOUT_SECONDS", "12")

    with patch("app.queue.redis.Redis.from_url") as from_url:
        get_redis()

    _, kwargs = from_url.call_args
    assert kwargs["socket_connect_timeout"] == 1.5
    assert kwargs["socket_timeout"] == 12.0
