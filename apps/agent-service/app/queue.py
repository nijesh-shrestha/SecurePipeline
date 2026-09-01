"""Redis key helpers for the agent service.

Key patterns are the contract shared with the gateway (see
`apps/gateway/src/queue.ts`) and are documented in
`Database_Schema_and_Data_Model.md` §3.
"""
from __future__ import annotations

import json
import os
from collections.abc import Callable
from typing import Any

import redis

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")


class RedisKeys:
    PR_QUEUE = "pr:queue"
    PR_DLQ = "pr:dlq"
    EVENTS_CHANNEL = "agent:events"
    AGENT_SESSION_TTL_SECONDS = 60 * 60 * 2  # 2h
    DIFF_CACHE_TTL_SECONDS = 60 * 60 * 24  # 24h

    @staticmethod
    def agent_session(pr_id: int) -> str:
        return f"agent:session:{pr_id}"

    @staticmethod
    def diff_cache(commit_sha: str) -> str:
        return f"cache:diff:{commit_sha}"


def get_redis() -> redis.Redis:
    return redis.Redis.from_url(REDIS_URL, decode_responses=True)


# --- queue ------------------------------------------------------------------


def enqueue_pr_job(job: dict[str, Any], conn: redis.Redis | None = None) -> None:
    """Push a job onto pr:queue (FIFO bridge back to the gateway for tests)."""
    conn = conn or get_redis()
    conn.lpush(RedisKeys.PR_QUEUE, json.dumps(job, sort_keys=True))


def pop_pr_job(conn: redis.Redis | None = None, timeout: int = 5) -> dict[str, Any] | None:
    """Blocking dequeue of the next PR job from pr:queue (BLPOP pairs with wallet LPUSH)."""
    conn = conn or get_redis()
    item = conn.blpop(RedisKeys.PR_QUEUE, timeout=timeout)
    if item is None:
        return None
    _, raw = item
    return json.loads(raw)


def push_dlq(job: dict[str, Any], reason: str, conn: redis.Redis | None = None) -> None:
    """Move a persistently-failing job to the dead letter queue."""
    conn = conn or get_redis()
    payload = {**job, "dlq_reason": reason, "failed_at": __import__("datetime").datetime.utcnow().isoformat()}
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