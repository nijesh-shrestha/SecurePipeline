"""Unit tests for the agent worker retry behavior."""

import sys
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import worker
import pytest
import threading


@pytest.fixture(autouse=True)
def mock_stream_queue(monkeypatch):
    monkeypatch.setattr(
        worker,
        "ensure_pr_consumer_group",
        lambda: None,
    )
    monkeypatch.setattr(
        worker,
        "claim_stale_stream_job",
        lambda: None,
    )
    monkeypatch.setattr(
        worker,
        "read_stream_job",
        lambda timeout: None,
    )


def test_run_worker_once_retries_then_succeeds(monkeypatch):
    job = {
        "job_id": "job-1",
        "pr_number": 42,
        "_attempts": 0,
    }

    process_mock = MagicMock(
        side_effect=[
            RuntimeError("Temporary GitHub API failure"),
            None,
        ]
    )

    dlq_mock = MagicMock()
    sleep_mock = MagicMock()

    monkeypatch.setattr(worker, "pop_pr_job", lambda timeout: job)
    monkeypatch.setattr(worker, "process_job", process_mock)
    monkeypatch.setattr(worker, "push_dlq", dlq_mock)
    monkeypatch.setattr(worker.time, "sleep", sleep_mock)

    result = worker.run_worker_once(
        MagicMock(),
        MagicMock(),
        retries=2,
    )

    assert result is True
    assert process_mock.call_count == 2

    attempts = [
        call.kwargs["final_attempt"]
        for call in process_mock.call_args_list
    ]

    assert attempts == [False, True]
    dlq_mock.assert_not_called()
    sleep_mock.assert_called_once_with(2)



def test_run_worker_once_moves_job_to_dlq_after_final_failure(monkeypatch):
    job = {
        "job_id": "job-2",
        "pr_number": 43,
        "_attempts": 0,
    }

    process_mock = MagicMock(
        side_effect=[
            RuntimeError("Temporary failure"),
            RuntimeError("Final failure"),
        ]
    )

    dlq_mock = MagicMock()
    sleep_mock = MagicMock()

    monkeypatch.setattr(worker, "pop_pr_job", lambda timeout: job)
    monkeypatch.setattr(worker, "process_job", process_mock)
    monkeypatch.setattr(worker, "push_dlq", dlq_mock)
    monkeypatch.setattr(worker.time, "sleep", sleep_mock)

    result = worker.run_worker_once(
        MagicMock(),
        MagicMock(),
        retries=2,
    )

    assert result is True
    assert process_mock.call_count == 2

    attempts = [
        call.kwargs["final_attempt"]
        for call in process_mock.call_args_list
    ]

    assert attempts == [False, True]

    dlq_mock.assert_called_once_with(
        job,
        "exceeded 2 attempts",
    )

    assert job["_attempts"] == 2
    sleep_mock.assert_called_once_with(2)


def test_run_worker_once_skips_job_already_being_processed(monkeypatch):
    job = {
        "job_id": "job-3",
        "pr_number": 44,
        "_attempts": 0,
    }

    process_mock = MagicMock(
        side_effect=worker.ReviewAlreadyProcessing()
    )
    dlq_mock = MagicMock()
    sleep_mock = MagicMock()

    monkeypatch.setattr(worker, "pop_pr_job", lambda timeout: job)
    monkeypatch.setattr(worker, "process_job", process_mock)
    monkeypatch.setattr(worker, "push_dlq", dlq_mock)
    monkeypatch.setattr(worker.time, "sleep", sleep_mock)

    result = worker.run_worker_once(
        MagicMock(),
        MagicMock(),
        retries=3,
    )

    assert result is True
    process_mock.assert_called_once()
    dlq_mock.assert_not_called()
    sleep_mock.assert_not_called()


def test_run_worker_once_returns_false_when_queue_is_empty(monkeypatch):
    pop_mock = MagicMock(return_value=None)
    process_mock = MagicMock()

    monkeypatch.setattr(worker, "pop_pr_job", pop_mock)
    monkeypatch.setattr(worker, "process_job", process_mock)

    result = worker.run_worker_once(
        MagicMock(),
        MagicMock(),
        retries=3,
    )

    assert result is False
    pop_mock.assert_called_once_with(timeout=1)
    process_mock.assert_not_called()


def test_process_job_skips_when_lock_is_already_owned(monkeypatch):
    job = {
        "job_id": "job-lock-1",
        "github_repo_id": 123,
        "repo_name": "test-org/test-repo",
        "pr_number": 42,
        "commit_sha": "abc123",
    }

    emit_mock = MagicMock()
    acquire_mock = MagicMock(return_value=False)
    create_report_mock = MagicMock(return_value=10)

    monkeypatch.setattr(worker, "_emit", emit_mock)
    monkeypatch.setattr(worker.db, "upsert_repository", lambda *args: 1)
    monkeypatch.setattr(
        worker.db,
        "create_report",
        create_report_mock,
    )
    monkeypatch.setattr(
        worker,
        "acquire_review_lock",
        acquire_mock,
    )

    github = MagicMock()
    orchestrator = MagicMock()

    try:
        worker.process_job(job, github, orchestrator)
        assert False, "Expected ReviewAlreadyProcessing"
    except worker.ReviewAlreadyProcessing:
        pass

    acquire_mock.assert_called_once()
    create_report_mock.assert_called_once_with(1, 42, "abc123")

    assert any(
        call.args[1] == "REVIEW_DEFERRED"
        for call in emit_mock.call_args_list
    )

    github.get_pull_request_diff.assert_not_called()
    orchestrator.security.run.assert_not_called()


def test_process_job_completes_successfully(monkeypatch):
    job = {
        "job_id": "job-success-1",
        "github_repo_id": 123,
        "repo_name": "test-org/test-repo",
        "pr_number": 42,
        "commit_sha": "abc123",
    }

    update_report_mock = MagicMock()
    release_lock_mock = MagicMock(return_value=True)
    emit_mock = MagicMock()

    monkeypatch.setattr(worker, "_emit", emit_mock)
    monkeypatch.setattr(worker, "_session", MagicMock())

    monkeypatch.setattr(
        worker.db,
        "upsert_repository",
        lambda *args: 1,
    )
    monkeypatch.setattr(
        worker.db,
        "create_report",
        lambda *args: 10,
    )
    monkeypatch.setattr(
        worker.db,
        "get_report_status",
        lambda report_id: "PENDING",
    )
    monkeypatch.setattr(
        worker.db,
        "update_report",
        update_report_mock,
    )

    monkeypatch.setattr(
        worker,
        "acquire_review_lock",
        lambda *args: True,
    )
    monkeypatch.setattr(
        worker,
        "renew_review_lock",
        lambda *args: True,
    )
    monkeypatch.setattr(
        worker,
        "release_review_lock",
        release_lock_mock,
    )

    github = MagicMock()
    github.get_pull_request_diff.return_value = "sample diff"

    orchestrator = MagicMock()
    orchestrator.gemini.embed.return_value = [0.1, 0.2]
    orchestrator.search_security_rules.return_value = ["rule-1"]
    orchestrator.security.run.return_value = []
    orchestrator.performance.run.return_value = []
    orchestrator.tests.run.return_value = ["test_example"]

    worker.process_job(job, github, orchestrator)

    # Verify the report was marked IN_PROGRESS and COMPLETED.
    update_report_mock.assert_any_call(10, status="IN_PROGRESS")
    update_report_mock.assert_any_call(10, status="COMPLETED")

    # Verify the diff was fetched and cached.
    github.get_pull_request_diff.assert_called_once_with(
        "test-org",
        "test-repo",
        42,
    )
    github.cache_diff.assert_called_once_with("sample diff", "abc123")

    # Verify all agents executed.
    orchestrator.security.run.assert_called_once()
    orchestrator.performance.run.assert_called_once()
    orchestrator.tests.run.assert_called_once()

    # Verify GitHub received a successful commit status.
    github.update_commit_status.assert_called_once()
    assert github.update_commit_status.call_args.args[3] == "success"

    # Verify the lock was released.
    release_lock_mock.assert_called_once()

    # Verify completion event was emitted.
    assert any(
        call.args[1] == "COMPLETED"
        for call in emit_mock.call_args_list
    )


def test_process_job_marks_report_failed_on_final_attempt(monkeypatch):
    job = {
        "job_id": "job-failure-1",
        "github_repo_id": 123,
        "repo_name": "test-org/test-repo",
        "pr_number": 42,
        "commit_sha": "abc123",
    }

    update_report_mock = MagicMock()
    release_lock_mock = MagicMock(return_value=True)
    emit_mock = MagicMock()

    monkeypatch.setattr(worker, "_emit", emit_mock)
    monkeypatch.setattr(worker, "_session", MagicMock())

    monkeypatch.setattr(
        worker.db,
        "upsert_repository",
        lambda *args: 1,
    )
    monkeypatch.setattr(
        worker.db,
        "create_report",
        lambda *args: 10,
    )
    monkeypatch.setattr(
        worker.db,
        "get_report_status",
        lambda report_id: "PENDING",
    )
    monkeypatch.setattr(
        worker.db,
        "update_report",
        update_report_mock,
    )

    monkeypatch.setattr(
        worker,
        "acquire_review_lock",
        lambda *args: True,
    )
    monkeypatch.setattr(
        worker,
        "renew_review_lock",
        lambda *args: True,
    )
    monkeypatch.setattr(
        worker,
        "release_review_lock",
        release_lock_mock,
    )

    github = MagicMock()
    github.get_pull_request_diff.return_value = "sample diff"

    orchestrator = MagicMock()
    orchestrator.gemini.embed.return_value = [0.1, 0.2]
    orchestrator.search_security_rules.return_value = ["rule-1"]
    orchestrator.security.run.side_effect = RuntimeError(
        "Security agent failed"
    )

    try:
        worker.process_job(
            job,
            github,
            orchestrator,
            final_attempt=True,
        )
        assert False, "Expected RuntimeError"
    except RuntimeError as exc:
        assert str(exc) == "Security agent failed"

    # Report must be marked FAILED.
    update_report_mock.assert_any_call(10, status="FAILED")

    # GitHub must receive a failure status.
    github.update_commit_status.assert_called_once()
    assert github.update_commit_status.call_args.args[3] == "failure"

    # Failure event must be emitted.
    assert any(
        call.args[1] == "FAILED"
        for call in emit_mock.call_args_list
    )

    # Lock must always be released.
    release_lock_mock.assert_called_once()


def test_process_job_keeps_report_in_progress_on_intermediate_failure(
    monkeypatch,
):
    job = {
        "job_id": "job-retry-1",
        "github_repo_id": 123,
        "repo_name": "test-org/test-repo",
        "pr_number": 42,
        "commit_sha": "abc123",
        "_attempts": 1,
    }

    update_report_mock = MagicMock()
    release_lock_mock = MagicMock(return_value=True)
    emit_mock = MagicMock()

    monkeypatch.setattr(worker, "_emit", emit_mock)
    monkeypatch.setattr(worker, "_session", MagicMock())

    monkeypatch.setattr(
        worker.db,
        "upsert_repository",
        lambda *args: 1,
    )
    monkeypatch.setattr(
        worker.db,
        "create_report",
        lambda *args: 10,
    )
    monkeypatch.setattr(
        worker.db,
        "get_report_status",
        lambda report_id: "PENDING",
    )
    monkeypatch.setattr(
        worker.db,
        "update_report",
        update_report_mock,
    )

    monkeypatch.setattr(worker, "acquire_review_lock", lambda *args: True)
    monkeypatch.setattr(worker, "renew_review_lock", lambda *args: True)
    monkeypatch.setattr(
        worker,
        "release_review_lock",
        release_lock_mock,
    )

    github = MagicMock()
    github.get_pull_request_diff.return_value = "sample diff"

    orchestrator = MagicMock()
    orchestrator.gemini.embed.return_value = [0.1, 0.2]
    orchestrator.search_security_rules.return_value = ["rule-1"]
    orchestrator.security.run.side_effect = RuntimeError(
        "Temporary security agent failure"
    )

    try:
        worker.process_job(
            job,
            github,
            orchestrator,
            final_attempt=False,
        )
        assert False, "Expected RuntimeError"
    except RuntimeError as exc:
        assert str(exc) == "Temporary security agent failure"

    # Report must remain IN_PROGRESS, not FAILED.
    update_report_mock.assert_any_call(10, status="IN_PROGRESS")
    assert not any(
        call.kwargs.get("status") == "FAILED"
        for call in update_report_mock.call_args_list
    )

    # GitHub must not receive a final failure status.
    github.update_commit_status.assert_not_called()

    # RETRYING event must be emitted.
    retry_events = [
        call
        for call in emit_mock.call_args_list
        if call.args[1] == "RETRYING"
    ]
    assert len(retry_events) == 1
    assert retry_events[0].args[2]["attempt"] == 2

    # Lock must be released.
    release_lock_mock.assert_called_once()


def test_process_job_does_not_update_report_after_losing_lock(monkeypatch):
    job = {
        "job_id": "job-lock-lost-1",
        "github_repo_id": 123,
        "repo_name": "test-org/test-repo",
        "pr_number": 42,
        "commit_sha": "abc123",
    }

    update_report_mock = MagicMock()
    release_lock_mock = MagicMock(return_value=False)
    emit_mock = MagicMock()

    monkeypatch.setattr(worker, "_emit", emit_mock)
    monkeypatch.setattr(worker, "_session", MagicMock())

    monkeypatch.setattr(worker.db, "upsert_repository", lambda *args: 1)
    monkeypatch.setattr(worker.db, "create_report", lambda *args: 10)
    monkeypatch.setattr(
        worker.db,
        "get_report_status",
        lambda report_id: "PENDING",
    )
    monkeypatch.setattr(
        worker.db,
        "update_report",
        update_report_mock,
    )

    monkeypatch.setattr(worker, "acquire_review_lock", lambda *args: True)
    monkeypatch.setattr(worker, "renew_review_lock", lambda *args: False)
    monkeypatch.setattr(
        worker,
        "release_review_lock",
        release_lock_mock,
    )

    github = MagicMock()
    github.get_pull_request_diff.return_value = "sample diff"

    orchestrator = MagicMock()
    orchestrator.gemini.embed.return_value = [0.1, 0.2]
    orchestrator.search_security_rules.return_value = ["rule-1"]
    orchestrator.security.run.return_value = []
    orchestrator.performance.run.return_value = []
    orchestrator.tests.run.return_value = []

    try:
        worker.process_job(job, github, orchestrator, final_attempt=True)
        assert False, "Expected RuntimeError"
    except RuntimeError as exc:
        assert str(exc) == "Review lock ownership could not be verified"

    # Report must not be marked FAILED or COMPLETED.
    assert not any(
        call.kwargs.get("status") in ("FAILED", "COMPLETED")
        for call in update_report_mock.call_args_list
    )

    # GitHub status must not be updated.
    github.update_commit_status.assert_not_called()

    # Lock release must still be attempted.
    release_lock_mock.assert_called_once()


def test_process_job_skips_already_completed_report(monkeypatch):
    job = {
        "job_id": "job-duplicate-1",
        "github_repo_id": 123,
        "repo_name": "test-org/test-repo",
        "pr_number": 42,
        "commit_sha": "abc123",
    }

    emit_mock = MagicMock()
    update_report_mock = MagicMock()
    release_lock_mock = MagicMock(return_value=True)

    monkeypatch.setattr(worker, "_emit", emit_mock)
    monkeypatch.setattr(worker, "_session", MagicMock())

    monkeypatch.setattr(worker.db, "upsert_repository", lambda *args: 1)
    monkeypatch.setattr(worker.db, "create_report", lambda *args: 10)
    monkeypatch.setattr(
        worker.db,
        "get_report_status",
        lambda report_id: "COMPLETED",
    )
    monkeypatch.setattr(
        worker.db,
        "update_report",
        update_report_mock,
    )

    monkeypatch.setattr(worker, "acquire_review_lock", lambda *args: True)
    monkeypatch.setattr(worker, "renew_review_lock", lambda *args: True)
    monkeypatch.setattr(
        worker,
        "release_review_lock",
        release_lock_mock,
    )

    github = MagicMock()
    orchestrator = MagicMock()

    worker.process_job(job, github, orchestrator)

    # No further processing or report updates should occur.
    update_report_mock.assert_not_called()
    github.get_pull_request_diff.assert_not_called()
    orchestrator.security.run.assert_not_called()

    # Duplicate event should be emitted.
    assert any(
        call.args[1] == "DUPLICATE_SKIPPED"
        for call in emit_mock.call_args_list
    )

    # Lock must still be released.
    release_lock_mock.assert_called_once()



def test_process_job_stops_when_heartbeat_loses_lock(monkeypatch):
    job = {
        "job_id": "job-heartbeat-1",
        "github_repo_id": 123,
        "repo_name": "test-org/test-repo",
        "pr_number": 42,
        "commit_sha": "abc123",
    }

    update_report_mock = MagicMock()
    release_lock_mock = MagicMock(return_value=False)
    emit_mock = MagicMock()

    monkeypatch.setattr(worker, "_emit", emit_mock)
    monkeypatch.setattr(worker, "_session", MagicMock())

    monkeypatch.setattr(worker.db, "upsert_repository", lambda *args: 1)
    monkeypatch.setattr(worker.db, "create_report", lambda *args: 10)
    monkeypatch.setattr(
        worker.db,
        "get_report_status",
        lambda report_id: "PENDING",
    )
    monkeypatch.setattr(
        worker.db,
        "update_report",
        update_report_mock,
    )

    monkeypatch.setattr(worker, "acquire_review_lock", lambda *args: True)

    # Simulate heartbeat failure after processing begins.
    renewal_calls = {"count": 0}

    def renew_lock(*args):
        renewal_calls["count"] += 1
        return renewal_calls["count"] == 1

    monkeypatch.setattr(worker, "renew_review_lock", renew_lock)

    monkeypatch.setattr(
        worker,
        "release_review_lock",
        release_lock_mock,
    )

    # Run the heartbeat synchronously without creating a real thread.
    class ImmediateEvent:
        def __init__(self):
            self.wait_calls = 0
            self._is_set = False

        def wait(self, timeout=None):
            self.wait_calls += 1
            return self._is_set

        def set(self):
            self._is_set = True

        def is_set(self):
            return self._is_set


    class ImmediateThread:
        def __init__(self, target, **kwargs):
            self.target = target

        def start(self):
            self.target()

        def join(self, timeout=None):
            pass


    monkeypatch.setattr(worker.threading, "Event", ImmediateEvent)
    monkeypatch.setattr(worker.threading, "Thread", ImmediateThread)

    github = MagicMock()
    github.get_pull_request_diff.return_value = "sample diff"

    orchestrator = MagicMock()
    orchestrator.gemini.embed.return_value = [0.1, 0.2]
    orchestrator.search_security_rules.return_value = ["rule-1"]
    orchestrator.security.run.return_value = []
    orchestrator.performance.run.return_value = []
    orchestrator.tests.run.return_value = []

    try:
        worker.process_job(job, github, orchestrator, final_attempt=True)
        assert False, "Expected RuntimeError"
    except RuntimeError as exc:
        assert str(exc) == "Review lock was lost"

    # Analysis results must not be persisted.
    assert not any(
        "vulnerabilities" in call.kwargs
        for call in update_report_mock.call_args_list
    )

    # GitHub status must not be updated.
    github.update_commit_status.assert_not_called()

    # Lock release must still be attempted.
    release_lock_mock.assert_called_once()



def test_stream_job_is_acknowledged_after_success(monkeypatch):
    job = {"job_id": "stream-1", "pr_number": 42, "_attempts": 0}

    ack_mock = MagicMock(return_value=True)

    monkeypatch.setattr(
        worker,
        "claim_stale_stream_job",
        lambda: ("1-0", job),
    )

    monkeypatch.setattr(
        worker,
        "process_job",
        MagicMock(),
    )

    monkeypatch.setattr(
        worker,
        "acknowledge_stream_job_if_owned",
        ack_mock,
    )

    monkeypatch.setattr(
        worker,
        "_start_stream_heartbeat",
        lambda message_id: (
            threading.Event(),
            MagicMock(),
            threading.Event(),
        ),
    )

    assert worker.run_worker_once(MagicMock(), MagicMock()) is True

    ack_mock.assert_called_once_with("1-0")


def test_stream_job_is_not_acknowledged_before_retry_succeeds(monkeypatch):
    job = {"job_id": "stream-2", "pr_number": 43, "_attempts": 0}

    process_mock = MagicMock(
        side_effect=[
            RuntimeError("temporary failure"),
            None,
        ]
    )

    ack_mock = MagicMock(return_value=True)

    monkeypatch.setattr(
        worker,
        "claim_stale_stream_job",
        lambda: ("2-0", job),
    )

    monkeypatch.setattr(
        worker,
        "process_job",
        process_mock,
    )

    monkeypatch.setattr(
        worker,
        "acknowledge_stream_job_if_owned",
        ack_mock,
    )

    monkeypatch.setattr(
        worker,
        "_start_stream_heartbeat",
        lambda message_id: (
            threading.Event(),
            MagicMock(),
            threading.Event(),
        ),
    )

    monkeypatch.setattr(worker.time, "sleep", MagicMock())

    assert worker.run_worker_once(
        MagicMock(),
        MagicMock(),
        retries=2,
    ) is True

    assert process_mock.call_count == 2

    ack_mock.assert_called_once_with("2-0")


def test_stream_job_is_not_acknowledged_if_dlq_write_fails(monkeypatch):
    job = {"job_id": "stream-3", "pr_number": 44, "_attempts": 0}

    dlq_mock = MagicMock(
        side_effect=RuntimeError("DLQ unavailable")
    )

    ack_mock = MagicMock()

    monkeypatch.setattr(
        worker,
        "claim_stale_stream_job",
        lambda: ("3-0", job),
    )

    monkeypatch.setattr(
        worker,
        "process_job",
        MagicMock(
            side_effect=RuntimeError("permanent failure")
        ),
    )

    monkeypatch.setattr(
        worker,
        "push_stream_job_to_dlq_and_ack",
        dlq_mock,
    )

    monkeypatch.setattr(
        worker,
        "acknowledge_stream_job_if_owned",
        MagicMock(return_value=True),
    )

    monkeypatch.setattr(
        worker,
        "_start_stream_heartbeat",
        lambda message_id: (
            threading.Event(),
            MagicMock(),
            threading.Event(),
        ),
    )

    try:
        worker.run_worker_once(
            MagicMock(),
            MagicMock(),
            retries=1,
        )
    except RuntimeError:
        pass

    dlq_mock.assert_called_once()

    ack_mock.assert_not_called()


def test_stream_heartbeat_is_stopped_after_processing(monkeypatch):
    job = {"job_id": "stream-4", "pr_number": 45, "_attempts": 0}
    stop_mock = MagicMock()
    thread_mock = MagicMock()

    monkeypatch.setattr(worker, "claim_stale_stream_job", lambda: ("4-0", job))
    monkeypatch.setattr(worker, "process_job", MagicMock())
    monkeypatch.setattr(
        worker,
        "acknowledge_stream_job_if_owned",
        MagicMock(return_value=True),
    )
    monkeypatch.setattr(
        worker, "_start_stream_heartbeat",
        lambda message_id: (
            stop_mock,
            thread_mock,
            MagicMock(),
        ),
    )

    worker.run_worker_once(MagicMock(), MagicMock())

    stop_mock.set.assert_called_once()
    thread_mock.join.assert_called_once_with(timeout=5)