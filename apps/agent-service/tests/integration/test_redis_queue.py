"""Integration tests for the real Redis queue."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import redis

from app.queue import enqueue_pr_job, pop_pr_job


REDIS_URL = "redis://:redis_local@127.0.0.1:16379/0"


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