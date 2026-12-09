"""Integration tests for distributed Redis review locks."""

import os
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import redis

from app.queue import (
    acquire_review_lock,
    release_review_lock,
    renew_review_lock,
)

REDIS_URL = os.getenv(
    "TEST_REDIS_URL",
    "redis://:redis_local@127.0.0.1:16379/0",
)

def test_two_workers_cannot_acquire_same_lock():
    worker_a = redis.Redis.from_url(
        REDIS_URL,
        decode_responses=True,
    )

    worker_b = redis.Redis.from_url(
        REDIS_URL,
        decode_responses=True,
    )

    repo_id = 999
    pr_number = 101
    commit_sha = f"test-{uuid.uuid4().hex}"

    token_a = f"worker-a-{uuid.uuid4().hex}"
    token_b = f"worker-b-{uuid.uuid4().hex}"

    try:
        # Worker A acquires the lock.
        acquired_a = acquire_review_lock(
            repo_id,
            pr_number,
            commit_sha,
            token_a,
            conn=worker_a,
            ttl=30,
        )

        assert acquired_a is True

        # Worker B attempts to acquire the same lock.
        acquired_b = acquire_review_lock(
            repo_id,
            pr_number,
            commit_sha,
            token_b,
            conn=worker_b,
            ttl=30,
        )

        assert acquired_b is False

        # Worker A releases its lock.
        released_a = release_review_lock(
            repo_id,
            pr_number,
            commit_sha,
            token_a,
            conn=worker_a,
        )

        assert released_a is True

        # Worker B can now acquire the lock.
        acquired_b_again = acquire_review_lock(
            repo_id,
            pr_number,
            commit_sha,
            token_b,
            conn=worker_b,
            ttl=30,
        )

        assert acquired_b_again is True

    finally:
        # Cleanup without relying on the lock owner.
        key = f"lock:pr-review:{repo_id}:{pr_number}:{commit_sha}"
        worker_a.delete(key)

        worker_a.close()
        worker_b.close()


def test_worker_cannot_release_another_workers_lock():
    client_a = redis.Redis.from_url(
        REDIS_URL,
        decode_responses=True,
    )

    client_b = redis.Redis.from_url(
        REDIS_URL,
        decode_responses=True,
    )

    repo_id = 999
    pr_number = 102
    commit_sha = f"test-{uuid.uuid4().hex}"

    token_a = f"worker-a-{uuid.uuid4().hex}"
    token_b = f"worker-b-{uuid.uuid4().hex}"

    key = f"lock:pr-review:{repo_id}:{pr_number}:{commit_sha}"

    try:
        # Worker A acquires the lock.
        assert (
            acquire_review_lock(
                repo_id,
                pr_number,
                commit_sha,
                token_a,
                conn=client_a,
                ttl=30,
            )
            is True
        )

        # Worker B attempts to release Worker A's lock.
        released = release_review_lock(
            repo_id,
            pr_number,
            commit_sha,
            token_b,
            conn=client_b,
        )

        assert released is False

        # Confirm Worker A's lock still exists.
        assert client_a.get(key) == token_a

        # Worker A can still release its own lock.
        assert (
            release_review_lock(
                repo_id,
                pr_number,
                commit_sha,
                token_a,
                conn=client_a,
            )
            is True
        )

    finally:
        client_a.delete(key)
        client_a.close()
        client_b.close()


def test_worker_can_renew_its_own_lock():
    client = redis.Redis.from_url(
        REDIS_URL,
        decode_responses=True,
    )

    repo_id = 999
    pr_number = 103
    commit_sha = f"test-{uuid.uuid4().hex}"
    token = f"worker-{uuid.uuid4().hex}"

    key = f"lock:pr-review:{repo_id}:{pr_number}:{commit_sha}"

    try:
        # Acquire a lock with a short TTL.
        assert (
            acquire_review_lock(
                repo_id,
                pr_number,
                commit_sha,
                token,
                conn=client,
                ttl=5,
            )
            is True
        )

        # Wait briefly so the original TTL decreases.
        time.sleep(2)

        # Renew the lock for another 10 seconds.
        renewed = renew_review_lock(
            repo_id,
            pr_number,
            commit_sha,
            token,
            conn=client,
            ttl=10,
        )

        assert renewed is True

        # Verify that the TTL was extended.
        remaining_ttl = client.ttl(key)

        assert 0 < remaining_ttl <= 10

        # Another worker must still be unable to acquire it.
        assert (
            acquire_review_lock(
                repo_id,
                pr_number,
                commit_sha,
                "another-worker",
                conn=client,
                ttl=10,
            )
            is False
        )

    finally:
        client.delete(key)
        client.close()


def test_expired_lock_can_be_acquired_by_another_worker():
    client_a = redis.Redis.from_url(
        REDIS_URL,
        decode_responses=True,
    )

    client_b = redis.Redis.from_url(
        REDIS_URL,
        decode_responses=True,
    )

    repo_id = 999
    pr_number = 104
    commit_sha = f"test-{uuid.uuid4().hex}"

    key = f"lock:pr-review:{repo_id}:{pr_number}:{commit_sha}"

    try:
        # Worker A acquires a lock for 2 seconds.
        assert (
            acquire_review_lock(
                repo_id,
                pr_number,
                commit_sha,
                "worker-a",
                conn=client_a,
                ttl=2,
            )
            is True
        )

        # Verify that the lock exists.
        assert client_a.get(key) == "worker-a"

        # Wait for the lock to expire.
        time.sleep(3)

        # Redis should have removed the expired lock.
        assert client_a.get(key) is None

        # Worker B should now acquire the lock.
        assert (
            acquire_review_lock(
                repo_id,
                pr_number,
                commit_sha,
                "worker-b",
                conn=client_b,
                ttl=10,
            )
            is True
        )

    finally:
        client_a.delete(key)
        client_a.close()
        client_b.close()


def test_concurrent_workers_only_one_acquires_lock():
    repo_id = 999
    pr_number = 105
    commit_sha = f"test-{uuid.uuid4().hex}"

    barrier = Barrier(2)

    def worker(worker_id):
        client = redis.Redis.from_url(
            REDIS_URL,
            decode_responses=True,
        )

        token = f"worker-{worker_id}-{uuid.uuid4().hex}"

        try:
            barrier.wait()

            acquired = acquire_review_lock(
                repo_id,
                pr_number,
                commit_sha,
                token,
                conn=client,
                ttl=30,
            )

            return acquired

        finally:
            client.close()

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(worker, ["A", "B"]))

        assert results.count(True) == 1
        assert results.count(False) == 1

    finally:
        key = f"lock:pr-review:{repo_id}:{pr_number}:{commit_sha}"

        cleanup_client = redis.Redis.from_url(
            REDIS_URL,
            decode_responses=True,
        )

        cleanup_client.delete(key)
        cleanup_client.close()
