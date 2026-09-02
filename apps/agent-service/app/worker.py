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

from . import db
from .github_client import GitHubClient, RepoRef, build_comment_messages
from .llm import GeminiClient
from .orchestrator import OrchestratorAgent
from .queue import (
    pop_pr_job,
    publish_agent_event,
    push_dlq,
    set_agent_session,
)

logger = logging.getLogger("securepipeline.worker")

MAX_RETRIES = int(os.getenv("JOB_MAX_RETRIES", "3"))
POLL_TIMEOUT = int(os.getenv("WORKER_POLL_TIMEOUT", "5"))
DASHBOARD_URL = os.getenv("DASHBOARD_URL", "http://localhost:3000")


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
) -> None:
    """Run the full pipeline for one dequeued job."""
    pr_number = int(job["pr_number"])
    commit_sha = job["commit_sha"]
    repo = RepoRef.from_full_name(job.get("repo_name", "/"))

    _emit(job, "PR_DEQUEUED", {"pr_id": pr_number})
    _session(job, status="IN_PROGRESS", current_agent="Diff Fetch", progress_percent="5")

    # --- Repo guarantee + report row --------------------------------------
    local_repo_id = db.upsert_repository(
        int(job["github_repo_id"]), job.get("repo_name", f"{repo.owner}/{repo.repo}")
    )
    report_id = db.create_report(local_repo_id, pr_number, commit_sha)
    db.update_report(report_id, status="IN_PROGRESS")

    start = time.monotonic()

    try:
        # --- Fetch diff ----------------------------------------------------
        diff = github.get_pull_request_diff(repo.owner, repo.repo, pr_number)
        # Also cache under the commit sha for repeat runs.
        github.fetch_diff(job["diff_url"], commit_sha)  # warm cache
        # Persist the raw diff so the dashboard DiffViewer can render it later.
        db.update_report(report_id, diff=diff)
        _emit(job, "DIFF_FETCHED", {"commit_sha": commit_sha, "bytes": len(diff)})
        _session(job, current_agent="RAG Query", progress_percent="20")

        # --- RAG query -----------------------------------------------------
        _emit(job, "RAG_QUERY_START", {"commit_sha": commit_sha})
        embedding = orchestrator.gemini.embed(diff)
        rules = orchestrator.search_security_rules(embedding)
        _emit(job, "RAG_QUERY_END", {"rule_count": len(rules)})

        # --- Agents ---------------------------------------------------------
        _emit(job, "SECURITY_SCAN")
        _session(job, current_agent="Security Auditor Agent", progress_percent="40")
        vulnerabilities = orchestrator.security.run(diff, rules)

        _emit(job, "PERF_SCAN")
        _session(job, current_agent="Performance Analyst Agent", progress_percent="65")
        performance_issues = orchestrator.performance.run(diff)

        _emit(job, "TEST_GEN")
        _session(job, current_agent="Unit Test Generator Agent", progress_percent="80")
        generated_tests = orchestrator.tests.run(diff)

        # --- Persist --------------------------------------------------------
        db.update_report(
            report_id,
            status="COMPLETED",
            vulnerabilities=vulnerabilities,
            performance_issues=performance_issues,
            generated_tests=generated_tests,
            execution_time_ms=int((time.monotonic() - start) * 1000),
        )

        # --- GitHub comments + status ---------------------------------------
        if vulnerabilities or performance_issues:
            comments = build_comment_messages(vulnerabilities, performance_issues)
            github.post_inline_comments(repo.owner, repo.repo, pr_number, commit_sha, comments)
            _emit(job, "COMMENTS_POSTED", {"comments": len(comments)})

        state = "success" if not vulnerabilities else "failure"
        critical = sum(1 for v in vulnerabilities if v["severity"] == "CRITICAL")
        description = (
            f"DevSecOps scan complete: {len(vulnerabilities)} vulnerabilities "
            f"({critical} critical), {len(performance_issues)} perf issues"
        )
        target_url = f"{DASHBOARD_URL}/reports/{report_id}"
        github.update_commit_status(repo.owner, repo.repo, commit_sha, state, description, target_url)
        _emit(job, "STATUS_UPDATED", {"state": state})

        _session(job, status="COMPLETED", current_agent="Done", progress_percent="100")
        _emit(job, "COMPLETED", {"report_id": report_id, "vulnerabilities": len(vulnerabilities)})

    except Exception as exc:
        logger.exception("job %s failed", job["job_id"])
        db.update_report(report_id, status="FAILED")
        try:
            github.update_commit_status(repo.owner, repo.repo, commit_sha, "failure", "DevSecOps scan failed")
        except Exception:
            logger.exception("failed to report failure status")
        _emit(job, "FAILED", {"error": str(exc)})
        raise


def run_worker_once(
    github: GitHubClient,
    orchestrator: OrchestratorAgent,
    retries: int = MAX_RETRIES,
) -> bool:
    """Dequeue and process a single job. Returns True if one was handled."""
    job = pop_pr_job(timeout=POLL_TIMEOUT)
    if job is None:
        return False

    attempt = 0
    while True:
        try:
            process_job(job, github, orchestrator)
            return True
        except Exception:
            attempt += 1
            current_attempt = attempt + int(job.get("_attempts", 0))
            if current_attempt >= retries:
                push_dlq(job, f"exceeded {retries} attempts")
                logger.error("job %s moved to DLQ", job["job_id"])
                return True
            job["_attempts"] = current_attempt
            time.sleep(min(2 ** attempt, 30))  # backoff between retries


def run_forever() -> None:
    """Run the worker loop indefinitely (used as the container entrypoint)."""
    logging.basicConfig(level=logging.INFO)

    db.ensure_schema()
    db.init_pool(max_size=int(os.getenv("MAX_WORKER_THREADS", "4")))

    gemini = GeminiClient()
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
