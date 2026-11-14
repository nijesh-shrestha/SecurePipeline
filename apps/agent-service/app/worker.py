"""Main worker loop for the agent service (M4.7).

Processes jobs from Redis ``pr:queue`` end to end:

  BLPOP → PR_DEQUEUED → fetch diff (DIFF_FETCHED) → RAG query
  (RAG_QUERY_START/END) → run 3 agents (SECURITY_SCAN, PERF_SCAN, TEST_GEN)
  → persist report → post GitHub inline comments (COMMENTS_POSTED) →
  update commit status (STATUS_UPDATED) → COMPLETED / FAILED.

Every event is published to the ``agent:events`` Pub/Sub channel so the
gateway can stream it to the dashboard. Retries up to 3 times, then moves the
job to the ``pr:dlq`` dead-letter queue.

Source of truth: PROJECT_PLAN.md 4.7, Tech_Stack_and_Architecture_Spec.md §4.
"""
from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timezone
from typing import Any
import threading
import uuid

from . import db
from .github_client import (
    GitHubClient,
    E2EGitHubClient,
    RepoRef,
    build_comment_messages,
)
from .llm import GeminiClient
from .orchestrator import OrchestratorAgent
from .queue import (
    RedisKeys,
    acquire_review_lock,
    pop_pr_job,
    publish_agent_event,
    push_dlq,
    release_review_lock,
    renew_review_lock,
    set_agent_session,
)

logger = logging.getLogger("securepipeline.worker")

MAX_RETRIES = int(os.getenv("JOB_MAX_RETRIES", "3"))
POLL_TIMEOUT = int(os.getenv("WORKER_POLL_TIMEOUT", "5"))
DASHBOARD_URL = os.getenv("DASHBOARD_URL", "http://localhost:3000")


class ReviewAlreadyProcessing(Exception):
    """Raised when another worker owns the PR review lock."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _emit(job: dict[str, Any], event: str, data: dict[str, Any] | None = None) -> None:
    msg = {
        "job_id": job["job_id"],
        "pr_id": job["pr_number"],
        "event": event,
        "data": data,
        "timestamp": _now(),
    }
    publish_agent_event(msg)
    logger.info("event=%s pr=%s", event, job["pr_number"])


def _session(job: dict[str, Any], **fields: str | int) -> None:
    set_agent_session(job["pr_number"], fields)


def process_job(
    job: dict[str, Any],
    github: GitHubClient,
    orchestrator: OrchestratorAgent,
    final_attempt: bool = True,
) -> None:
    """Run the full pipeline for one dequeued job with distributed locking."""

    pr_number = int(job["pr_number"])
    commit_sha = job["commit_sha"]
    repo = RepoRef.from_full_name(job.get("repo_name", "/"))

    _emit(job, "PR_DEQUEUED", {"pr_id": pr_number})

    # --- Repo guarantee + report row --------------------------------------
    local_repo_id = db.upsert_repository(
        int(job["github_repo_id"]),
        job.get("repo_name", f"{repo.owner}/{repo.repo}"),
    )

    report_id = db.create_report(
        local_repo_id,
        pr_number,
        commit_sha,
    )

    # --- Distributed lock -------------------------------------------------
    lock_token = str(uuid.uuid4())

    lock_acquired = acquire_review_lock(
        local_repo_id,
        pr_number,
        commit_sha,
        lock_token,
    )

    if not lock_acquired:
        _emit(job, "REVIEW_DEFERRED", {
            "reason": "Another worker is processing this PR commit"
        })
        raise ReviewAlreadyProcessing()

    stop_heartbeat = threading.Event()
    lock_lost = threading.Event()

    def heartbeat() -> None:
        interval = max(
            1,
            RedisKeys.REVIEW_LOCK_TTL_SECONDS // 3,
        )

        while not stop_heartbeat.wait(interval):
            try:
                renewed = renew_review_lock(
                    local_repo_id,
                    pr_number,
                    commit_sha,
                    lock_token,
                )

                if not renewed:
                    lock_lost.set()
                    logger.error(
                        "review lock lost for PR #%s commit %s",
                        pr_number,
                        commit_sha,
                    )
                    return

            except Exception:
                lock_lost.set()
                logger.exception(
                    "failed to renew review lock for PR #%s",
                    pr_number,
                )
                return

    def ensure_lock_owned() -> None:
        if lock_lost.is_set():
            raise RuntimeError("Review lock was lost")

        if not renew_review_lock(
            local_repo_id,
            pr_number,
            commit_sha,
            lock_token,
        ):
            lock_lost.set()
            raise RuntimeError("Review lock ownership could not be verified")

    heartbeat_thread = threading.Thread(
        target=heartbeat,
        name=f"review-lock-{pr_number}",
        daemon=True,
    )

    heartbeat_thread.start()

    start = time.monotonic()

    try:
        # --- Skip already completed reports -------------------------------
        report_status = db.get_report_status(report_id)

        if report_status == "COMPLETED":
            _session(
                job,
                status="COMPLETED",
                current_agent="Already completed",
                progress_percent="100",
            )

            _emit(job, "DUPLICATE_SKIPPED", {
                "report_id": report_id,
            })

            return

        # --- Start processing ---------------------------------------------
        db.update_report(report_id, status="IN_PROGRESS")

        _session(
            job,
            status="IN_PROGRESS",
            current_agent="Diff Fetch",
            progress_percent="5",
        )

        # --- Fetch diff ----------------------------------------------------
        diff = github.get_pull_request_diff(
            repo.owner,
            repo.repo,
            pr_number,
        )

        github.cache_diff(diff, commit_sha)

        db.update_report(report_id, diff=diff)

        _emit(job, "DIFF_FETCHED", {
            "commit_sha": commit_sha,
            "bytes": len(diff),
        })

        _session(job, current_agent="RAG Query", progress_percent="20")

        # --- RAG query -----------------------------------------------------
        _emit(job, "RAG_QUERY_START", {"commit_sha": commit_sha})

        embedding = orchestrator.gemini.embed(diff)
        rules = orchestrator.search_security_rules(embedding)

        _emit(job, "RAG_QUERY_END", {"rule_count": len(rules)})

        # --- Security agent -----------------------------------------------
        _emit(job, "SECURITY_SCAN")

        _session(
            job,
            current_agent="Security Auditor Agent",
            progress_percent="40",
        )

        vulnerabilities = orchestrator.security.run(diff, rules)

        # --- Performance agent --------------------------------------------
        _emit(job, "PERF_SCAN")

        _session(
            job,
            current_agent="Performance Analyst Agent",
            progress_percent="65",
        )

        performance_issues = orchestrator.performance.run(diff)

        # --- Test generator -----------------------------------------------
        _emit(job, "TEST_GEN")

        _session(
            job,
            current_agent="Unit Test Generator Agent",
            progress_percent="80",
        )

        generated_tests = orchestrator.tests.run(diff)

        # --- Verify ownership before persisting --------------------------
        ensure_lock_owned()

        # --- Persist -------------------------------------------------------
        db.update_report(
            report_id,
            vulnerabilities=vulnerabilities,
            performance_issues=performance_issues,
            generated_tests=generated_tests,
            execution_time_ms=int(
                (time.monotonic() - start) * 1000
            ),
        )

        # --- GitHub comments + status -------------------------------------
        if vulnerabilities or performance_issues:
            ensure_lock_owned()

            comments = build_comment_messages(
                vulnerabilities,
                performance_issues,
            )

            github.post_inline_comments(
                repo.owner,
                repo.repo,
                pr_number,
                commit_sha,
                comments,
            )

            _emit(job, "COMMENTS_POSTED", {
                "comments": len(comments),
            })

        ensure_lock_owned()

        state = (
            "failure"
            if vulnerabilities or performance_issues
            else "success"
        )

        critical = sum(
            1
            for v in vulnerabilities
            if v["severity"] == "CRITICAL"
        )

        description = (
            f"DevSecOps scan complete: {len(vulnerabilities)} vulnerabilities "
            f"({critical} critical), {len(performance_issues)} perf issues"
        )

        target_url = f"{DASHBOARD_URL}/reports/{report_id}"

        github.update_commit_status(
            repo.owner,
            repo.repo,
            commit_sha,
            state,
            description,
            target_url,
        )

        db.update_report(report_id, status="COMPLETED")

        _emit(job, "STATUS_UPDATED", {"state": state})

        _session(
            job,
            status="COMPLETED",
            current_agent="Done",
            progress_percent="100",
        )

        _emit(job, "COMPLETED", {
            "report_id": report_id,
            "vulnerabilities": len(vulnerabilities),
        })

    except Exception as exc:
        logger.exception("job %s failed", job["job_id"])

        # Never modify the report if another worker may own the lock.
        owns_lock = False

        if not lock_lost.is_set():
            try:
                owns_lock = renew_review_lock(
                    local_repo_id,
                    pr_number,
                    commit_sha,
                    lock_token,
                )
            except Exception:
                logger.exception("could not verify review lock ownership")

        if owns_lock and final_attempt:
            db.update_report(report_id, status="FAILED")

            try:
                github.update_commit_status(
                    repo.owner,
                    repo.repo,
                    commit_sha,
                    "failure",
                    "DevSecOps scan failed",
                )
            except Exception:
                logger.exception("failed to report failure status")

        elif owns_lock:
            logger.warning(
                "job %s failed on an intermediate attempt; "
                "report remains IN_PROGRESS",
                job["job_id"],
            )
        else:
            logger.warning(
                "not updating report or GitHub status because lock ownership "
                "was lost for PR #%s",
                pr_number,
            )

        if final_attempt:
            _emit(job, "FAILED", {"error": str(exc)})
        else:
            _emit(job, "RETRYING", {
                "error": str(exc),
                "attempt": int(job.get("_attempts", 0)) + 1,
            })
        raise

    finally:
        # Stop heartbeat before releasing the lock.
        stop_heartbeat.set()
        heartbeat_thread.join(timeout=5)

        try:
            released = release_review_lock(
                local_repo_id,
                pr_number,
                commit_sha,
                lock_token,
            )

            logger.info(
                "review lock released=%s pr=%s",
                released,
                pr_number,
            )

        except Exception:
            logger.exception(
                "failed to release review lock for PR #%s",
                pr_number,
            )


def run_worker_once(
    github: GitHubClient,
    orchestrator: OrchestratorAgent,
    retries: int = MAX_RETRIES,
) -> bool:
    """Dequeue and process a single job. Returns True if one was handled."""
    job = pop_pr_job(timeout=POLL_TIMEOUT)

    if job is None:
        return False

    while True:
        current_attempt = int(job.get("_attempts", 0)) + 1
        final_attempt = current_attempt >= retries

        try:
            process_job(
                job,
                github,
                orchestrator,
                final_attempt=final_attempt,
            )
            return True

        except ReviewAlreadyProcessing:
            logger.info("job %s is already being processed", job["job_id"])
            return True

        except Exception:
            job["_attempts"] = current_attempt

            if final_attempt:
                push_dlq(job, f"exceeded {retries} attempts")
                logger.exception(
                    "job %s moved to DLQ after %s attempts",
                    job["job_id"],
                    current_attempt,
                )
                return True

            logger.warning(
                "job %s failed on attempt %s/%s; retrying",
                job["job_id"],
                current_attempt,
                retries,
            )
            time.sleep(min(2 ** current_attempt, 30))


def run_forever() -> None:
    """Run the worker loop indefinitely (used as the container entrypoint)."""
    logging.basicConfig(level=logging.INFO)

    db.ensure_schema()
    db.init_pool(max_size=int(os.getenv("MAX_WORKER_THREADS", "4")))

    gemini = GeminiClient()
    if os.getenv("E2E_MODE", "false").lower() == "true":
        github = E2EGitHubClient()
        logger.info("E2E mode enabled: using mock GitHub client")
    else:
        github = GitHubClient()
    orchestrator = OrchestratorAgent(gemini)

    logger.info("worker starting; polling pr:queue")
    while True:
        try:
            run_worker_once(github, orchestrator)
        except KeyboardInterrupt:
            logger.info("worker stopped")
            break
        except Exception:
            logger.exception("unhandled worker error; continuing")
            time.sleep(1)


if __name__ == "__main__":
    run_forever()
