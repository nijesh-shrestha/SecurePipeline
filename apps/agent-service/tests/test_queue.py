"""Unit tests for Redis queue and distributed review locks."""

"""Unit tests for Redis queue and distributed review locks."""

import sys
import json
from pathlib import Path
import unittest
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.queue import (
    STREAM_CONSUMER,
    RedisKeys,
    acquire_review_lock,
    enqueue_pr_job,
    pop_pr_job,
    release_review_lock,
    renew_review_lock,
    ensure_pr_consumer_group,
    enqueue_stream_job,
    read_stream_job,
    claim_stale_stream_job,
    acknowledge_stream_job,
    heartbeat_stream_job,
    migrate_legacy_queue,
    STREAM_CLAIM_IDLE_MS,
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


def test_ensure_consumer_group():
    client = MagicMock()
    ensure_pr_consumer_group(conn=client)

    client.xgroup_create.assert_called_once_with(
        name=RedisKeys.PR_STREAM,
        groupname=RedisKeys.PR_STREAM_GROUP,
        id="0-0",
        mkstream=True,
    )


def test_enqueue_stream_job():
    client = MagicMock()
    job = {"job_id": "job-1", "pr_number": 42}
    client.xadd.return_value = "1-0"

    result = enqueue_stream_job(job, conn=client)

    assert result == "1-0"
    client.xadd.assert_called_once_with(
        RedisKeys.PR_STREAM,
        {"payload": json.dumps(job, sort_keys=True)},
    )


def test_read_stream_job():
    client = MagicMock()
    job = {"job_id": "job-1", "pr_number": 42}
    client.xreadgroup.return_value = [
        (
            RedisKeys.PR_STREAM,
            [("1-0", {"payload": json.dumps(job)})],
        )
    ]

    result = read_stream_job(conn=client, timeout=5)

    assert result == ("1-0", job)
    client.xreadgroup.assert_called_once()


def test_acknowledge_stream_job():
    client = MagicMock()
    client.xack.return_value = 1

    result = acknowledge_stream_job("1-0", conn=client)

    assert result == 1
    client.xack.assert_called_once_with(
        RedisKeys.PR_STREAM,
        RedisKeys.PR_STREAM_GROUP,
        "1-0",
    )


def test_heartbeat_stream_job():
    client = MagicMock()
    client.eval.return_value = 1

    result = heartbeat_stream_job("1-0", conn=client)

    assert result is True

    client.eval.assert_called_once()

    args, kwargs = client.eval.call_args

    assert args[1:] == (
        1,
        RedisKeys.PR_STREAM,
        RedisKeys.PR_STREAM_GROUP,
        "1-0",
        STREAM_CONSUMER,
    )


def test_claim_stale_stream_job():
    client = MagicMock()
    job = {"job_id": "job-1", "pr_number": 42}

    client.xautoclaim.return_value = (
        "0-0",
        [("1-0", {"payload": json.dumps(job)})],
        [],
    )

    result = claim_stale_stream_job(conn=client)

    assert result == ("1-0", job)
    client.xautoclaim.assert_called_once_with(
        name=RedisKeys.PR_STREAM,
        groupname=RedisKeys.PR_STREAM_GROUP,
        consumername=STREAM_CONSUMER,
        min_idle_time=STREAM_CLAIM_IDLE_MS,
        start_id="0-0",
        count=1,
    )


def test_migrate_legacy_queue():
    client = MagicMock()
    client.eval.return_value = 3

    result = migrate_legacy_queue(conn=client)

    assert result == 3
    client.eval.assert_called_once_with(
        unittest.mock.ANY,
        2,
        RedisKeys.PR_QUEUE,
        RedisKeys.PR_STREAM,
    )