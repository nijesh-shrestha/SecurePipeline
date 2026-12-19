"""Bounded Redis startup readiness retries.

Redis can be briefly unreachable while a fresh cluster is still pulling images,
scheduling the pod, or configuring DNS. The agent service must not crash (and
be restarted in a loop) for that ordinary cold-start window. These helpers
retry temporary DNS/connection/timeout failures with exponential backoff,
stop cleanly when asked to shut down, and never retry forever.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

import redis

logger = logging.getLogger(__name__)

# Configuration errors that a retry cannot fix. Note that AuthenticationError
# is a subclass of ConnectionError in redis-py, so it must be checked first.
_PERMANENT_REDIS_ERRORS = (
    redis.exceptions.AuthenticationError,
    redis.exceptions.NoPermissionError,
)

# Temporary network/DNS/timeout/connection failures. OSError covers
# socket.gaierror (including "Temporary failure in name resolution") when a
# connection or test double raises it directly.
_RETRYABLE_REDIS_ERRORS = (redis.exceptions.RedisError, OSError)

DEFAULT_STARTUP_MAX_ATTEMPTS = 12
DEFAULT_RETRY_BASE_DELAY_SECONDS = 0.5
DEFAULT_RETRY_MAX_DELAY_SECONDS = 10.0
DEFAULT_STARTUP_WAIT_SECONDS = 120.0


def _env_number(name: str, default: float, *, integer: bool) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be a number") from exc
    if integer:
        return float(max(1, int(value)))
    return max(0.0, value)


@dataclass(frozen=True)
class RedisRetryPolicy:
    """Bounds for the startup Redis readiness wait."""

    max_attempts: int = DEFAULT_STARTUP_MAX_ATTEMPTS
    base_delay_seconds: float = DEFAULT_RETRY_BASE_DELAY_SECONDS
    max_delay_seconds: float = DEFAULT_RETRY_MAX_DELAY_SECONDS
    max_wait_seconds: float = DEFAULT_STARTUP_WAIT_SECONDS

    @classmethod
    def from_env(cls) -> RedisRetryPolicy:
        return cls(
            max_attempts=int(
                _env_number(
                    "REDIS_STARTUP_MAX_ATTEMPTS",
                    DEFAULT_STARTUP_MAX_ATTEMPTS,
                    integer=True,
                )
            ),
            base_delay_seconds=_env_number(
                "REDIS_RETRY_BASE_DELAY_SECONDS",
                DEFAULT_RETRY_BASE_DELAY_SECONDS,
                integer=False,
            ),
            max_delay_seconds=_env_number(
                "REDIS_RETRY_MAX_DELAY_SECONDS",
                DEFAULT_RETRY_MAX_DELAY_SECONDS,
                integer=False,
            ),
            max_wait_seconds=_env_number(
                "REDIS_STARTUP_WAIT_SECONDS",
                DEFAULT_STARTUP_WAIT_SECONDS,
                integer=False,
            ),
        )


def _describe(exc: BaseException) -> str:
    message = str(exc).strip()
    return f"{type(exc).__name__}: {message}" if message else type(exc).__name__


def wait_for_redis(
    client: redis.Redis | None = None,
    *,
    client_factory: Callable[[], redis.Redis] | None = None,
    on_client: Callable[[redis.Redis], None] | None = None,
    policy: RedisRetryPolicy | None = None,
    stop_event: threading.Event | None = None,
) -> bool:
    """Wait for Redis to answer PING, with bounded exponential backoff.

    Returns ``True`` as soon as Redis responds. Returns ``False`` when the
    attempt or total wait budget is exhausted, on a permanent configuration
    error (such as invalid credentials), or when ``stop_event`` is set.
    """
    if client is None and client_factory is None:
        raise ValueError("client or client_factory is required")

    active_policy = policy or RedisRetryPolicy.from_env()
    attempts = max(1, active_policy.max_attempts)
    max_delay = max(0.0, active_policy.max_delay_seconds)
    delay = max(0.0, min(active_policy.base_delay_seconds, max_delay))
    deadline = time.monotonic() + max(0.0, active_policy.max_wait_seconds)
    active_client = client

    for attempt in range(1, attempts + 1):
        if stop_event is not None and stop_event.is_set():
            logger.info("Redis startup retry cancelled before attempt %d", attempt)
            return False

        failure: BaseException | None = None

        if active_client is None:
            if client_factory is None:  # pragma: no cover - validated above
                raise RuntimeError("client_factory is required without a client")
            try:
                active_client = client_factory()
                if on_client is not None:
                    on_client(active_client)
            except _PERMANENT_REDIS_ERRORS as exc:
                logger.error(
                    "Redis client construction was rejected permanently: %s",
                    _describe(exc),
                )
                return False
            except _RETRYABLE_REDIS_ERRORS as exc:
                failure = exc
            except Exception:
                logger.exception("Unexpected error constructing Redis client")
                return False

        if active_client is not None:
            try:
                if not active_client.ping():
                    raise redis.exceptions.ConnectionError(
                        "Redis PING returned a falsy response"
                    )
                logger.info("Redis is ready (attempt %d/%d)", attempt, attempts)
                return True
            except _PERMANENT_REDIS_ERRORS as exc:
                logger.error(
                    "Redis rejected the agent service credentials permanently: %s",
                    _describe(exc),
                )
                return False
            except _RETRYABLE_REDIS_ERRORS as exc:
                failure = exc
            except Exception:
                logger.exception("Unexpected error checking Redis readiness")
                return False

        assert failure is not None

        if attempt >= attempts:
            logger.error(
                "Redis still unavailable after %d attempt(s): %s",
                attempt,
                _describe(failure),
            )
            return False

        now = time.monotonic()
        remaining = deadline - now
        if remaining <= 0:
            logger.error(
                "Redis unavailable after the %.1fs startup wait budget "
                "(%d attempt(s)): %s",
                active_policy.max_wait_seconds,
                attempt,
                _describe(failure),
            )
            return False

        wait_seconds = min(delay, remaining)
        logger.warning(
            "Redis not ready on attempt %d/%d (%s); retrying in %.3fs",
            attempt,
            attempts,
            _describe(failure),
            wait_seconds,
        )

        if stop_event is not None:
            if stop_event.wait(wait_seconds):
                logger.info("Redis startup retry cancelled during backoff")
                return False
        elif wait_seconds > 0:
            time.sleep(wait_seconds)

        delay = min(max_delay, delay * 2)

    return False
