"""Unit tests for Redis queue and distributed review locks."""

"""Unit tests for Redis queue and distributed review locks."""

import sys
import json
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.queue import (
    RedisKeys,
    acquire_review_lock,
    enqueue_pr_job,
    pop_pr_job,
    release_review_lock,
    renew_review_lock,
)


def test_acquire_review_lock():
    redis_mock = MagicMock()
    redis_mock.set.side_effect = [True, None]

    first = acquire_review_lock(
        1, 42, "commit123", "worker-1", conn=redis_mock
    )
    second = acquire_review_lock(
        1, 42, "commit123", "worker-2", conn=redis_mock
    )

    assert first is True
    assert second is False

    redis_mock.set.assert_any_call(
        "lock:pr-review:1:42:commit123",
        "worker-1",
        nx=True,
        ex=RedisKeys.REVIEW_LOCK_TTL_SECONDS,
    )


def test_release_review_lock_only_owner():
    redis_mock = MagicMock()
    redis_mock.eval.side_effect = [1, 0]

    owner_release = release_review_lock(
        1, 42, "commit123", "worker-1", conn=redis_mock
    )
    other_release = release_review_lock(
        1, 42, "commit123", "worker-2", conn=redis_mock
    )

    assert owner_release is True
    assert other_release is False
    assert redis_mock.eval.call_count == 2


def test_renew_review_lock_only_owner():
    redis_mock = MagicMock()
    redis_mock.eval.side_effect = [1, 0]

    owner_renewal = renew_review_lock(
        1, 42, "commit123", "worker-1", conn=redis_mock
    )
    other_renewal = renew_review_lock(
        1, 42, "commit123", "worker-2", conn=redis_mock
    )

    assert owner_renewal is True
    assert other_renewal is False
    assert redis_mock.eval.call_count == 2


def test_enqueue_uses_lpush():
    redis_mock = MagicMock()
    job = {"job_id": "job-1", "pr_number": 42}

    enqueue_pr_job(job, conn=redis_mock)

    redis_mock.lpush.assert_called_once_with(
        RedisKeys.PR_QUEUE,
        json.dumps(job, sort_keys=True),
    )


def test_pop_uses_brpop_and_returns_job():
    redis_mock = MagicMock()
    job = {"job_id": "job-1", "pr_number": 42}
    redis_mock.brpop.return_value = (
        RedisKeys.PR_QUEUE,
        json.dumps(job),
    )

    result = pop_pr_job(conn=redis_mock, timeout=5)

    assert result == job
    redis_mock.brpop.assert_called_once_with(
        RedisKeys.PR_QUEUE,
        timeout=5,
    )


def test_pop_returns_none_when_queue_is_empty():
    redis_mock = MagicMock()
    redis_mock.brpop.return_value = None

    result = pop_pr_job(conn=redis_mock, timeout=5)

    assert result is None
