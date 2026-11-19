"""Integration tests for the real Redis queue."""

import os
import sys
from pathlib import Path

import redis
import uuid

from app.queue import (
    RedisKeys,
    enqueue_pr_job,
    enqueue_stream_job,
    ensure_pr_consumer_group,
    pop_pr_job,
    push_stream_job_to_dlq_and_ack,
    read_stream_job,
)

from app.queue import enqueue_pr_job, pop_pr_job

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))



REDIS_URL = os.getenv(
    "REDIS_URL",
    "redis://127.0.0.1:16380/0",
)

def test_redis_queue_fifo():
    client = redis.Redis.from_url(
        REDIS_URL,
        decode_responses=True,
    )

    jobs = [
        {"pr_number": 101, "commit_sha": "commit-a"},
        {"pr_number": 102, "commit_sha": "commit-b"},
        {"pr_number": 103, "commit_sha": "commit-c"},
    ]

    try:
        # Ensure the shared queue is empty before testing.
        # Only run this test when no worker is consuming jobs.
        client.delete("pr:queue")

        for job in jobs:
            enqueue_pr_job(job, conn=client)

        results = [
            pop_pr_job(conn=client, timeout=2)
            for _ in range(3)
        ]

        assert results == jobs

    finally:
        client.delete("pr:queue")
        client.close()



def test_dlq_failure_does_not_acknowledge_stream_job(monkeypatch):
    client = redis.Redis.from_url(
        REDIS_URL,
        decode_responses=True,
    )

    suffix = uuid.uuid4().hex
    stream_key = f"test:pr:stream:{suffix}"
    dlq_key = f"test:pr:dlq:{suffix}"
    group_name = f"test:pr:workers:{suffix}"

    # Temporarily redirect the queue functions to isolated Redis keys.
    monkeypatch.setattr(RedisKeys, "PR_STREAM", stream_key)
    monkeypatch.setattr(RedisKeys, "PR_DLQ", dlq_key)
    monkeypatch.setattr(RedisKeys, "PR_STREAM_GROUP", group_name)

    job = {
        "pr_number": 999,
        "commit_sha": f"test-{suffix}",
    }

    try:
        # Create the consumer group and enqueue a job.
        ensure_pr_consumer_group(conn=client)
        enqueue_stream_job(job, conn=client)

        # Read the job, making it pending for this consumer.
        result = read_stream_job(conn=client, timeout=1)
        assert result is not None

        message_id, received_job = result
        assert received_job == job

        # Deliberately make the DLQ key the wrong Redis type.
        client.set(dlq_key, "not-a-list")

        # The current implementation may raise WRONGTYPE because
        # it acknowledges the message before attempting LPUSH.
        try:
            moved = push_stream_job_to_dlq_and_ack(
                message_id,
                job,
                "test failure",
                conn=client,
            )
        except redis.exceptions.ResponseError:
            moved = None

        # The original message MUST remain pending.
        pending = client.xpending(stream_key, group_name)
        assert pending["pending"] == 1

        # The invalid DLQ value must remain unchanged.
        assert client.get(dlq_key) == "not-a-list"

        # A failed move must not report success.
        assert moved is False

    finally:
        client.delete(stream_key, dlq_key)
        client.close()
