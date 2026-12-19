"""Redis key helpers for the agent service.

Key patterns are the contract shared with the gateway (see
`apps/gateway/src/queue.ts`) and are documented in
`Database_Schema_and_Data_Model.md` §3.
"""

from __future__ import annotations

import json
import os
import socket
import time
import uuid
from collections.abc import Callable
from typing import Any

import redis

if os.getenv("ENVIRONMENT") == "production" and not os.getenv("REDIS_URL"):
    raise RuntimeError("REDIS_URL must be set in production")

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:16379/0")


class RedisKeys:
    PR_QUEUE = "pr:queue"
    PR_DLQ = "pr:dlq"
    EVENTS_CHANNEL = "agent:events"
    AGENT_SESSION_TTL_SECONDS = 60 * 60 * 2  # 2h
    DIFF_CACHE_TTL_SECONDS = 60 * 60 * 24  # 24h
    REVIEW_LOCK_TTL_SECONDS = 300
    PR_STREAM = "pr:stream"
    PR_STREAM_GROUP = "pr:workers"

    @staticmethod
    def agent_session(pr_id: int) -> str:
        return f"agent:session:{pr_id}"

    @staticmethod
    def diff_cache(commit_sha: str) -> str:
        return f"cache:diff:{commit_sha}"


STREAM_CONSUMER = f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:8]}"

# Pending jobs become eligible for recovery after this idle period.
STREAM_CLAIM_IDLE_MS = 10 * 60 * 1000
STREAM_CLAIM_CURSOR = "0-0"


DEFAULT_REDIS_CONNECT_TIMEOUT_SECONDS = 2.0
DEFAULT_REDIS_SOCKET_TIMEOUT_SECONDS = 15.0


def _redis_timeout(name: str, default: str) -> float:
    raw = os.getenv(name, default)
    try:
        return max(0.1, float(raw))
    except ValueError as exc:
        raise RuntimeError(f"{name} must be a number") from exc


def get_redis() -> redis.Redis:
    return redis.Redis.from_url(
        os.getenv("REDIS_URL", REDIS_URL),
        username=os.getenv("REDIS_USERNAME") or None,
        password=os.getenv("REDIS_PASSWORD") or None,
        decode_responses=True,
        # Bound DNS/connect attempts so a dead Redis cannot hang readiness or
        # startup retries indefinitely. The socket timeout stays comfortably
        # above the worker's blocking stream read timeout.
        socket_connect_timeout=_redis_timeout(
            "REDIS_CONNECT_TIMEOUT_SECONDS",
            str(DEFAULT_REDIS_CONNECT_TIMEOUT_SECONDS),
        ),
        socket_timeout=_redis_timeout(
            "REDIS_SOCKET_TIMEOUT_SECONDS",
            str(DEFAULT_REDIS_SOCKET_TIMEOUT_SECONDS),
        ),
    )


def acquire_review_lock(
    repo_id: int,
    pr_number: int,
    commit_sha: str,
    token: str,
    conn: redis.Redis | None = None,
    ttl: int = RedisKeys.REVIEW_LOCK_TTL_SECONDS,
) -> bool:
    """Acquire an exclusive lock for a repository PR commit."""
    conn = conn or get_redis()

    key = f"lock:pr-review:{repo_id}:{pr_number}:{commit_sha}"

    return bool(
        conn.set(
            key,
            token,
            nx=True,
            ex=ttl,
        )
    )


def release_review_lock(
    repo_id: int,
    pr_number: int,
    commit_sha: str,
    token: str,
    conn: redis.Redis | None = None,
) -> bool:
    """Release a lock only if the caller still owns it."""
    conn = conn or get_redis()

    key = f"lock:pr-review:{repo_id}:{pr_number}:{commit_sha}"

    release_script = """
    if redis.call('GET', KEYS[1]) == ARGV[1] then
        return redis.call('DEL', KEYS[1])
    end
    return 0
    """

    return bool(
        conn.eval(
            release_script,
            1,
            key,
            token,
        )
    )


def renew_review_lock(
    repo_id: int,
    pr_number: int,
    commit_sha: str,
    token: str,
    conn: redis.Redis | None = None,
    ttl: int = RedisKeys.REVIEW_LOCK_TTL_SECONDS,
) -> bool:
    """Extend the lock only if the caller still owns it."""
    conn = conn or get_redis()

    key = f"lock:pr-review:{repo_id}:{pr_number}:{commit_sha}"

    renew_script = """
    if redis.call('GET', KEYS[1]) == ARGV[1] then
        return redis.call('EXPIRE', KEYS[1], ARGV[2])
    end
    return 0
    """

    return bool(
        conn.eval(
            renew_script,
            1,
            key,
            token,
            ttl,
        )
    )


# --- queue ------------------------------------------------------------------


def enqueue_pr_job(job: dict[str, Any], conn: redis.Redis | None = None) -> None:
    """Push a job onto pr:queue (FIFO bridge back to the gateway for tests)."""
    conn = conn or get_redis()
    conn.lpush(RedisKeys.PR_QUEUE, json.dumps(job, sort_keys=True))


def pop_pr_job(
    conn: redis.Redis | None = None, timeout: int = 5
) -> dict[str, Any] | None:
    """Blocking FIFO dequeue; pairs with LPUSH."""
    conn = conn or get_redis()
    item = conn.brpop(RedisKeys.PR_QUEUE, timeout=timeout)
    if item is None:
        return None
    _, raw = item
    return json.loads(raw)


def push_dlq(job: dict[str, Any], reason: str, conn: redis.Redis | None = None) -> None:
    """Move a persistently-failing job to the dead letter queue."""
    conn = conn or get_redis()
    payload = {
        **job,
        "dlq_reason": reason,
        "failed_at": __import__("datetime").datetime.utcnow().isoformat(),
    }
    conn.lpush(RedisKeys.PR_DLQ, json.dumps(payload, sort_keys=True))


# --- session state ----------------------------------------------------------


def set_agent_session(
    pr_id: int,
    fields: dict[str, str | int],
    conn: redis.Redis | None = None,
    ttl: int = RedisKeys.AGENT_SESSION_TTL_SECONDS,
) -> None:
    """Track live pipeline state for a PR (DB spec §3.B)."""
    conn = conn or get_redis()
    key = RedisKeys.agent_session(pr_id)
    conn.hset(key, mapping={k: str(v) for k, v in fields.items()})
    conn.expire(key, ttl)


# --- pub/sub ----------------------------------------------------------------


def publish_agent_event(event: dict[str, Any], conn: redis.Redis | None = None) -> int:
    """Broadcast a pipeline lifecycle event to the gateway socket relay."""
    conn = conn or get_redis()
    return conn.publish(RedisKeys.EVENTS_CHANNEL, json.dumps(event, sort_keys=True))


def subscribe_agent_events(
    handler: Callable[[dict[str, Any]], None],
    conn: redis.Redis | None = None,
) -> tuple[redis.client.PubSub, redis.client.PubSubWorkerThread]:
    """Subscribe to agent events (used by the gateway relay and internal tests).

    Starts a background listener thread so ``handler`` fires asynchronously the
    moment a message is published; redis-py's handler callbacks only run while a
    message loop is consuming. Returns ``(pubsub, thread)``; call ``thread.stop()``
    to unsubscribe.
    """
    conn = conn or get_redis()

    def wrapped(message: dict[str, Any]) -> None:
        if message.get("type") == "message":
            handler(json.loads(message["data"]))

    pubsub = conn.pubsub(ignore_subscribe_messages=True)
    pubsub.subscribe(**{RedisKeys.EVENTS_CHANNEL: wrapped})
    thread = pubsub.run_in_thread(sleep_time=0.01, daemon=True)
    return pubsub, thread


def ensure_pr_consumer_group(
    conn: redis.Redis | None = None,
) -> None:
    """Create the PR worker consumer group if it does not exist."""
    conn = conn or get_redis()

    try:
        conn.xgroup_create(
            name=RedisKeys.PR_STREAM,
            groupname=RedisKeys.PR_STREAM_GROUP,
            id="0-0",
            mkstream=True,
        )
    except redis.exceptions.ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise


def enqueue_stream_job(
    job: dict[str, Any],
    conn: redis.Redis | None = None,
) -> str:
    """Add a PR job to the Redis Stream."""
    conn = conn or get_redis()

    return conn.xadd(
        RedisKeys.PR_STREAM,
        {"payload": json.dumps(job, sort_keys=True)},
    )


def read_stream_job(
    conn: redis.Redis | None = None,
    timeout: int = 5,
) -> tuple[str, dict[str, Any]] | None:
    """Read one new job through the consumer group."""
    conn = conn or get_redis()

    result = conn.xreadgroup(
        groupname=RedisKeys.PR_STREAM_GROUP,
        consumername=STREAM_CONSUMER,
        streams={RedisKeys.PR_STREAM: ">"},
        count=1,
        block=timeout * 1000,
    )

    if not result:
        return None

    _, messages = result[0]
    message_id, fields = messages[0]

    return message_id, json.loads(fields["payload"])


def claim_stale_stream_job(
    conn: redis.Redis | None = None,
) -> tuple[str, dict[str, Any]] | None:
    """Recover abandoned jobs while continuing through the pending list."""
    global STREAM_CLAIM_CURSOR

    conn = conn or get_redis()

    next_cursor, messages, _ = conn.xautoclaim(
        name=RedisKeys.PR_STREAM,
        groupname=RedisKeys.PR_STREAM_GROUP,
        consumername=STREAM_CONSUMER,
        min_idle_time=STREAM_CLAIM_IDLE_MS,
        start_id=STREAM_CLAIM_CURSOR,
        count=1,
    )

    STREAM_CLAIM_CURSOR = next_cursor

    if not messages:
        return None

    message_id, fields = messages[0]
    return message_id, json.loads(fields["payload"])


def acknowledge_stream_job(
    message_id: str,
    conn: redis.Redis | None = None,
) -> int:
    """Acknowledge a completed stream job."""
    conn = conn or get_redis()

    return conn.xack(
        RedisKeys.PR_STREAM,
        RedisKeys.PR_STREAM_GROUP,
        message_id,
    )


_HEARTBEAT_STREAM_JOB_SCRIPT = """
local pending = redis.call(
    'XPENDING',
    KEYS[1],
    ARGV[1],
    ARGV[2],
    ARGV[2],
    1
)

if #pending == 0 or pending[1][2] ~= ARGV[3] then
    return 0
end

local claimed = redis.call(
    'XCLAIM',
    KEYS[1],
    ARGV[1],
    ARGV[3],
    0,
    ARGV[2],
    'JUSTID'
)

if #claimed == 0 then
    return 0
end

return 1
"""

_ACK_STREAM_JOB_SCRIPT = """
local pending = redis.call(
    'XPENDING',
    KEYS[1],
    ARGV[1],
    ARGV[2],
    ARGV[2],
    1
)

if #pending == 0 or pending[1][2] ~= ARGV[3] then
    return 0
end

return redis.call('XACK', KEYS[1], ARGV[1], ARGV[2])
"""


_DLQ_AND_ACK_STREAM_JOB_SCRIPT = """
-- Verify that the message is pending for the expected consumer.
local pending = redis.call(
    'XPENDING',
    KEYS[1],
    ARGV[1],
    ARGV[2],
    ARGV[2],
    1
)

if #pending == 0 or pending[1][2] ~= ARGV[3] then
    return 0
end

-- Validate the DLQ key before performing any writes.
local dlq_type = redis.call('TYPE', KEYS[2]).ok

if dlq_type ~= 'none' and dlq_type ~= 'list' then
    return 0
end

-- Insert into DLQ first.
redis.call('LPUSH', KEYS[2], ARGV[4])

-- Acknowledge only after successful insertion.
local acknowledged = redis.call(
    'XACK',
    KEYS[1],
    ARGV[1],
    ARGV[2]
)

if acknowledged ~= 1 then
    -- This should not normally happen after the pending check.
    -- Do not report success if acknowledgement fails.
    return 0
end

return 1
"""


def heartbeat_stream_job(message_id: str, conn=None) -> bool:
    conn = conn or get_redis()

    result = conn.eval(
        _HEARTBEAT_STREAM_JOB_SCRIPT,
        1,
        RedisKeys.PR_STREAM,
        RedisKeys.PR_STREAM_GROUP,
        message_id,
        STREAM_CONSUMER,
    )

    return bool(result)


def migrate_legacy_queue(
    conn: redis.Redis | None = None,
) -> int:
    """Move existing pr:queue jobs into pr:stream without losing them."""
    conn = conn or get_redis()

    migration_script = """
    local moved = 0

    while true do
        local payload = redis.call('RPOP', KEYS[1])

        if not payload then
            break
        end

        redis.call(
            'XADD',
            KEYS[2],
            '*',
            'payload',
            payload
        )

        moved = moved + 1
    end

    return moved
    """

    return int(
        conn.eval(
            migration_script,
            2,
            RedisKeys.PR_QUEUE,
            RedisKeys.PR_STREAM,
        )
    )


def acknowledge_stream_job_if_owned(
    message_id: str,
    conn=None,
) -> bool:
    conn = conn or get_redis()

    result = conn.eval(
        _ACK_STREAM_JOB_SCRIPT,
        1,
        RedisKeys.PR_STREAM,
        RedisKeys.PR_STREAM_GROUP,
        message_id,
        STREAM_CONSUMER,
    )

    return bool(result)


def push_stream_job_to_dlq_and_ack(
    message_id: str,
    job: dict[str, Any],
    reason: str,
    conn=None,
) -> bool:
    conn = conn or get_redis()

    payload = {
        **job,
        "dlq_reason": reason,
        "failed_at": time.time(),
    }

    result = conn.eval(
        _DLQ_AND_ACK_STREAM_JOB_SCRIPT,
        2,
        RedisKeys.PR_STREAM,
        RedisKeys.PR_DLQ,
        RedisKeys.PR_STREAM_GROUP,
        message_id,
        STREAM_CONSUMER,
        json.dumps(payload),
    )

    return bool(result)
