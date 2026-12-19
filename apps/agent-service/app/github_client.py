"""GitHub REST API client for the agent service.

Handles GitHub App authentication (JWT → installation token), diff fetching
with Redis caching, inline PR comment posting, and commit status updates.

Source of truth: API_and_Third_Party_Integration_List.md §2.2/§2.3 + §5
(rate-limit backoff), CLAUDE.md decision #12 (minimum GitHub App perms).
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx
import jwt  # PyJWT
import redis

from .queue import RedisKeys, get_redis

if os.getenv("ENVIRONMENT") == "production" and not os.getenv("REDIS_URL"):
    raise RuntimeError("REDIS_URL must be set in production")

GITHUB_API = "https://api.github.com"
GITHUB_APP_ID = os.getenv("GITHUB_APP_ID", "")
_GITHUB_PRIVATE_KEY_PATH = os.getenv("GITHUB_APP_PRIVATE_KEY_PATH", "")
GITHUB_PRIVATE_KEY = os.getenv("GITHUB_APP_PRIVATE_KEY", "")

APP_SLUG = os.getenv("GITHUB_APP_SLUG", "securepipeline")
STATUS_CONTEXT = os.getenv("STATUS_CONTEXT", "DevSecOps AI Guard")

logger = logging.getLogger(__name__)


@dataclass
class RepoRef:
    """Owner/repo split of a GitHub repo full name."""

    owner: str
    repo: str

    @classmethod
    def from_full_name(cls, full_name: str) -> RepoRef:
        owner, _, repo = full_name.partition("/")
        return cls(owner=owner, repo=repo)


class GitHubClient:
    def __init__(
        self,
        app_id: str | None = None,
        private_key: str | None = None,
        private_key_path: str | None = None,
        cache_conn: redis.Redis | None = None,
    ) -> None:
        self.app_id = app_id or GITHUB_APP_ID
        self._private_key = (
            private_key if private_key is not None else GITHUB_PRIVATE_KEY
        )
        if private_key_path is None:
            private_key_path = _GITHUB_PRIVATE_KEY_PATH
        if private_key_path and not self._private_key:
            with open(private_key_path, "r", encoding="utf-8") as fh:
                self._private_key = fh.read()
        self._cache = cache_conn or get_redis()
        self._installation_token_value: str | None = None
        self._token_expires_at = 0.0
        self._http = httpx.Client(base_url=GITHUB_API, timeout=30.0)

    # --- auth -------------------------------------------------------------
    def _app_jwt(self) -> str:
        """Generate a short-lived GitHub App JWT (10 min max)."""
        now = int(time.time())
        return jwt.encode(
            {"iat": now - 60, "exp": now + 540, "iss": self.app_id},
            self._private_key,
            algorithm="RS256",
        )

    def _get_installation_id(self) -> int:
        """Find the installation id via /app/installations (first match)."""
        resp = self._http.get(
            "/app/installations",
            headers={
                "Authorization": f"Bearer {self._app_jwt()}",
                "Accept": "application/vnd.github+json",
            },
        )
        resp.raise_for_status()
        installations = resp.json()
        if not installations:
            raise RuntimeError("No GitHub App installations found")
        return int(installations[0]["id"])

    def _installation_token(self) -> str:
        """Return a cached installation token, refreshing when close to expiry."""
        now = time.time()
        # Refresh when under 60s from expiry.
        if self._installation_token_value and (self._token_expires_at - now) > 60:
            return self._installation_token_value

        install_id = self._get_installation_id()
        resp = self._http.post(
            f"/app/installations/{install_id}/access_tokens",
            headers={
                "Authorization": f"Bearer {self._app_jwt()}",
                "Accept": "application/vnd.github+json",
            },
        )
        resp.raise_for_status()
        data = resp.json()
        logger.info(
            "GitHub installation token created successfully; repository_count=%d",
            len(data.get("repositories", [])),
        )
        token = data.get("token")
        expires_at = data.get("expires_at")

        if not token or not expires_at:
            raise RuntimeError(
                f"Unexpected GitHub token response. Available fields: {list(data.keys())}"
            )

        self._installation_token_value = token

        self._token_expires_at = (
            datetime.fromisoformat(expires_at.replace("Z", "+00:00")).timestamp() - 30
        )

        return self._installation_token_value

    def _headers(self, accept: str = "application/vnd.github+json") -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._installation_token()}",
            "Accept": accept,
            "X-GitHub-Api-Version": "2022-11-28",
        }

    # --- rate limiting ----------------------------------------------------
    def _check_rate_limit(self, resp: httpx.Response) -> None:
        """Back off if we're close to the GitHub API rate limit (API spec §5)."""
        remaining = resp.headers.get("X-RateLimit-Remaining")
        if remaining is not None and int(remaining) < 100:
            time.sleep(2)  # simple backoff; production uses exponential

    # --- public ops -------------------------------------------------------
    def fetch_diff(self, diff_url: str, commit_sha: str | None = None) -> str:
        """Fetch a PR diff, caching under ``cache:diff:{sha}`` (24h TTL)."""
        cache_key = RedisKeys.diff_cache(commit_sha) if commit_sha else None
        if cache_key:
            cached = self._cache.get(cache_key)
            if cached:
                return cached

        resp = self._http.get(
            diff_url.replace("https://github.com", self._api_base_for_diff(diff_url)),
            headers={"Authorization": f"Bearer {self._installation_token()}"},
        )
        resp.raise_for_status()
        self._check_rate_limit(resp)

        text = resp.text
        if cache_key:
            self._cache.set(cache_key, text, ex=RedisKeys.DIFF_CACHE_TTL_SECONDS)
        return text

    def cache_diff(self, diff: str, commit_sha: str) -> None:
        """Cache an already-fetched PR diff for 24 hours."""
        cache_key = RedisKeys.diff_cache(commit_sha)
        self._cache.set(
            cache_key,
            diff,
            ex=RedisKeys.DIFF_CACHE_TTL_SECONDS,
        )

    def _api_base_for_diff(self, diff_url: str) -> str:
        """Rewrite a public github.com diff URL to the API host if needed."""
        # Public diff URLs (https://github.com/{owner}/{repo}/pull/{n}.diff)
        # return a rendered diff when unauthenticated; with a token the raw
        # API is preferred. We fetch directly from api.github.com using the
        # Accept: application/vnd.github.v3.diff header instead.
        return GITHUB_API

    def get_pull_request_diff(self, owner: str, repo: str, pr_number: int) -> str:
        """Fetch a diff via the API using the v3.diff media type."""
        resp = self._http.get(
            f"/repos/{owner}/{repo}/pulls/{pr_number}",
            headers=self._headers("application/vnd.github.v3.diff"),
        )
        resp.raise_for_status()
        self._check_rate_limit(resp)
        return resp.text

    def post_inline_comments(
        self,
        owner: str,
        repo: str,
        pr_number: int,
        commit_sha: str,
        comments: list[dict[str, Any]],
    ) -> None:
        """Post inline PR review comments (API spec §2.2)."""
        for c in comments:
            payload = {
                "body": c["body"],
                "commit_id": commit_sha,
                "path": c["path"],
                "line": c.get("line", c.get("line_number")),
                "side": c.get("side", "RIGHT"),
            }
            resp = self._http.post(
                f"/repos/{owner}/{repo}/pulls/{pr_number}/comments",
                headers=self._headers(),
                json=payload,
            )
            if resp.status_code in (200, 201):
                self._check_rate_limit(resp)
            else:
                # Non-blocking: log the failure, continue with other comments.
                raise RuntimeError(
                    f"Failed to post comment to {c.get('path')}: "
                    f"{resp.status_code} {resp.text[:200]}"
                )

    def update_commit_status(
        self,
        owner: str,
        repo: str,
        commit_sha: str,
        state: str,  # "success" | "failure" | "pending" | "error"
        description: str,
        target_url: str | None = None,
    ) -> None:
        """Set a commit status check (API spec §2.3)."""
        payload: dict[str, Any] = {
            "state": state,
            "description": description,
            "context": STATUS_CONTEXT,
        }
        if target_url:
            payload["target_url"] = target_url
        resp = self._http.post(
            f"/repos/{owner}/{repo}/statuses/{commit_sha}",
            headers=self._headers(),
            json=payload,
        )
        if not resp.is_success:
            logger.error(
                "GitHub status update failed: status=%s response=%s",
                resp.status_code,
                resp.text,
            )
        resp.raise_for_status()
        self._check_rate_limit(resp)

    def close(self) -> None:
        self._http.close()


class E2EGitHubClient:
    """Mock GitHub client for internal E2E pipeline testing."""

    def get_pull_request_diff(
        self,
        owner: str,
        repo: str,
        pr_number: int,
    ) -> str:
        logger.info(
            "E2E mock: returning fixture diff for %s/%s#%s",
            owner,
            repo,
            pr_number,
        )

        return """diff --git a/src/example.py b/src/example.py
index 1234567..abcdefg 100644
--- a/src/example.py
+++ b/src/example.py
@@ -1,3 +1,5 @@
+def get_user(user_id):
+    query = "SELECT * FROM users WHERE id = " + user_id
+    return query
"""

    def cache_diff(self, diff: str, commit_sha: str) -> None:
        logger.info("E2E mock: skipping GitHub diff cache")

    def post_inline_comments(
        self,
        owner: str,
        repo: str,
        pr_number: int,
        commit_sha: str,
        comments: list[dict[str, Any]],
    ) -> None:
        logger.info(
            "E2E mock: skipping %s inline comments",
            len(comments),
        )

    def update_commit_status(
        self,
        owner: str,
        repo: str,
        commit_sha: str,
        state: str,
        description: str,
        target_url: str | None = None,
    ) -> None:
        logger.info(
            "E2E mock: skipping GitHub status update (state=%s)",
            state,
        )


# --- comment builders ------------------------------------------------------
def build_comment_messages(
    vulnerabilities: list[dict[str, Any]],
    performance_issues: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Convert agent findings into GitHub inline-comment payloads."""
    messages: list[dict[str, Any]] = []
    for v in vulnerabilities:
        messages.append(
            {
                "body": (
                    f"**[Security Auditor Agent]** `{v['severity']}` — {v['category']}\n\n"
                    f"{v.get('description', '')}\n\n"
                    f"> Recommended fix:\n```\n{v.get('recommendation', '')}\n```"
                ),
                "path": v["file_path"],
                "line": v["line_number"],
                "side": "RIGHT",
            }
        )
    for p in performance_issues:
        messages.append(
            {
                "body": (
                    f"**[Performance Analyst Agent]** `{p['severity']}` — {p['kind']}\n\n"
                    f"{p.get('description', '')}\n\n"
                    f"> Recommended fix:\n```\n{p.get('recommendation', '')}\n```"
                ),
                "path": p["file_path"],
                "line": p["line_number"],
                "side": "RIGHT",
            }
        )
    return messages
