"""Integration tests for bounded Redis startup readiness against real sockets."""

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import redis

from app.redis_startup import RedisRetryPolicy, wait_for_redis

REDIS_URL = os.getenv(
    "TEST_REDIS_URL",
    "redis://localhost:6379/15",
)


def test_wait_for_redis_succeeds_against_a_real_redis_server():
    client = redis.Redis.from_url(
        REDIS_URL,
        decode_responses=True,
        socket_connect_timeout=1.0,
        socket_timeout=2.0,
    )

    try:
        policy = RedisRetryPolicy(
            max_attempts=2,
            base_delay_seconds=0.01,
            max_delay_seconds=0.02,
            max_wait_seconds=1.0,
        )
        assert wait_for_redis(client, policy=policy) is True
    finally:
        client.close()


def test_wait_for_redis_exhausts_against_an_unreachable_port_within_budget():
    # Port 1 on loopback is closed in the test environment; connection refusal
    # should exhaust the small retry policy quickly without leaking a long wait.
    client = redis.Redis.from_url(
        "redis://127.0.0.1:1/0",
        decode_responses=True,
        socket_connect_timeout=0.2,
        socket_timeout=0.2,
    )
    policy = RedisRetryPolicy(
        max_attempts=2,
        base_delay_seconds=0.01,
        max_delay_seconds=0.02,
        max_wait_seconds=1.0,
    )

    started = time.monotonic()
    try:
        assert wait_for_redis(client, policy=policy) is False
    finally:
        client.close()
    elapsed = time.monotonic() - started
    assert elapsed < 2.0
