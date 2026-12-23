import hashlib
from contextlib import nullcontext

import httpx
import pytest

from app import auth, main
from app.auth import get_current_user


class _Connection:
    def __init__(
        self,
        row: tuple | None = None,
        rows: list[tuple] | None = None,
    ) -> None:
        self.query = ""
        self.params: tuple = ()
        self.row = row
        self.rows = rows or []

    def execute(self, query: str, params: tuple) -> "_Connection":
        self.query = query
        self.params = params
        return self

    def fetchall(self) -> list:
        return self.rows

    def fetchone(self) -> tuple | None:
        return self.row


class _Pool:
    def __init__(
        self,
        row: tuple | None = None,
        rows: list[tuple] | None = None,
    ) -> None:
        self.connection_mock = _Connection(row, rows)

    def connection(self):
        return nullcontext(self.connection_mock)


class _MetricsRedis:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def llen(self, key: str) -> int:
        self.calls.append(("llen", key))
        return {"pr:queue": 4, "pr:dlq": 2}[key]

    def scan_iter(self, match: str, count: int = 10):
        self.calls.append(("scan_iter", match))
        yield from ["agent:session:one", "agent:session:two"]


async def _get_reports() -> httpx.Response:
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        return await client.get("/api/v1/reports?limit=7&offset=2")


async def _get_report(report_id: str = "report-1") -> httpx.Response:
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        return await client.get(f"/api/v1/reports/{report_id}")


async def _request(
    method: str,
    path: str,
    *,
    cookie: str | None = None,
    headers: dict[str, str] | None = None,
    json_body: dict[str, object] | None = None,
) -> httpx.Response:
    transport = httpx.ASGITransport(app=main.app)
    cookies = (
        {"securepipeline_session": cookie}
        if cookie is not None
        else None
    )
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
        cookies=cookies,
    ) as client:
        return await client.request(
            method,
            path,
            headers=headers,
            json=json_body,
        )


async def _get_repositories() -> httpx.Response:
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        return await client.get("/api/v1/repositories")


async def _get_rules() -> httpx.Response:
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        return await client.get("/api/v1/rules?limit=5&offset=2")


async def _get_settings() -> httpx.Response:
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        return await client.get("/api/v1/settings")


async def _get_metrics() -> httpx.Response:
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        return await client.get("/api/v1/metrics")


async def _post_rule() -> httpx.Response:
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        return await client.post(
            "/api/v1/rules",
            json={"rule_title": "New rule", "content": "Rule content"},
        )


async def _post_rag_search() -> httpx.Response:
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        return await client.post(
            "/api/v1/rag/search",
            json={"query": "security query", "limit": 4},
        )


def _report_row(has_access: bool) -> tuple:
    return (
        "report-1",
        17,
        42,
        "commit-sha",
        "completed",
        123,
        "created-at",
        "updated-at",
        "owner/repo",
        "[]",
        "[]",
        "generated tests",
        "diff content",
        has_access,
    )


FORGED_IDENTITY_HEADERS = {
    "X-User-ID": "admin-id",
    "X-User-Email": "admin@example.com",
    "X-User-Role": "admin",
    "X-Authenticated-User": "admin-id",
    "X-Forwarded-User": "admin-id",
    "X-Forwarded-Email": "admin@example.com",
    "X-Forwarded-Role": "admin",
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "json_body"),
    [
        ("GET", "/api/v1/reports", None),
        ("GET", "/api/v1/reports/report-1", None),
        ("GET", "/api/v1/repositories", None),
        ("GET", "/api/v1/settings", None),
        (
            "POST",
            "/api/v1/rules",
            {"rule_title": "Forged rule", "content": "Must not be created"},
        ),
        (
            "POST",
            "/api/v1/rag/search",
            {"query": "security query", "limit": 4},
        ),
        ("GET", "/api/v1/metrics", None),
    ],
)
async def test_protected_endpoints_reject_forged_identity_headers_without_cookie(
    monkeypatch,
    method: str,
    path: str,
    json_body: dict[str, object] | None,
):
    def fail_if_database_accessed():
        raise AssertionError("Unauthenticated request reached the database")

    monkeypatch.setattr(auth.db, "init_pool", fail_if_database_accessed)

    response = await _request(
        method,
        path,
        headers=FORGED_IDENTITY_HEADERS,
        json_body=json_body,
    )

    assert response.status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("session_state", "session_guard"),
    [
        ("invalid", "s.token_hash = %s"),
        ("expired", "s.expires_at > CURRENT_TIMESTAMP"),
        ("revoked", "s.revoked_at IS NULL"),
    ],
)
async def test_invalid_expired_and_revoked_sessions_are_rejected(
    monkeypatch,
    session_state: str,
    session_guard: str,
):
    session_token = f"{session_state}-session-token"
    pool = _Pool(row=None)
    monkeypatch.setattr(auth.db, "init_pool", lambda: pool)

    response = await _request(
        "GET",
        "/api/v1/reports",
        cookie=session_token,
        headers=FORGED_IDENTITY_HEADERS,
    )

    assert response.status_code == 401
    assert pool.connection_mock.params == (
        hashlib.sha256(session_token.encode()).hexdigest(),
    )
    assert session_guard in pool.connection_mock.query
    assert "s.revoked_at IS NULL" in pool.connection_mock.query
    assert "s.expires_at > CURRENT_TIMESTAMP" in pool.connection_mock.query
    assert "u.is_active = TRUE" in pool.connection_mock.query
    assert "u.email_verified_at IS NOT NULL" in pool.connection_mock.query


@pytest.mark.asyncio
async def test_valid_session_can_access_its_repository_report(monkeypatch):
    session_token = "valid-member-session-token"
    session_pool = _Pool(
        row=("member-id", "member@example.com", "Member", "member")
    )
    report_pool = _Pool(_report_row(has_access=True))
    monkeypatch.setattr(auth.db, "init_pool", lambda: session_pool)
    monkeypatch.setattr(main, "_db", report_pool)

    response = await _request(
        "GET",
        "/api/v1/reports/report-1",
        cookie=session_token,
    )

    assert response.status_code == 200
    assert response.json()["id"] == "report-1"
    assert session_pool.connection_mock.params == (
        hashlib.sha256(session_token.encode()).hexdigest(),
    )
    assert report_pool.connection_mock.params == (
        "member",
        "member-id",
        "report-1",
    )


@pytest.mark.asyncio
async def test_valid_member_cannot_access_another_repositories_report_despite_forged_admin_headers(
    monkeypatch,
):
    session_token = "valid-member-session-token"
    session_pool = _Pool(
        row=("member-id", "member@example.com", "Member", "member")
    )
    report_pool = _Pool(_report_row(has_access=False))
    monkeypatch.setattr(auth.db, "init_pool", lambda: session_pool)
    monkeypatch.setattr(main, "_db", report_pool)

    response = await _request(
        "GET",
        "/api/v1/reports/report-1",
        cookie=session_token,
        headers=FORGED_IDENTITY_HEADERS,
    )

    assert response.status_code == 403
    assert report_pool.connection_mock.params == (
        "member",
        "member-id",
        "report-1",
    )


@pytest.mark.asyncio
async def test_list_reports_requires_authentication():
    response = await _get_reports()

    assert response.status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("role", "user_id"),
    [("admin", "admin-id"), ("member", "member-id")],
)
async def test_list_reports_scopes_rows_and_preserves_pagination(
    monkeypatch,
    role: str,
    user_id: str,
):
    pool = _Pool()
    monkeypatch.setattr(main, "_db", pool)
    monkeypatch.setitem(
        main.app.dependency_overrides,
        get_current_user,
        lambda: {"id": user_id, "platform_role": role},
    )

    response = await _get_reports()

    assert response.status_code == 200
    assert response.json() == []
    assert "rm.repository_id = r.repo_id" in pool.connection_mock.query
    assert "rm.user_id = %s" in pool.connection_mock.query
    assert "ORDER BY r.created_at DESC" in pool.connection_mock.query
    assert "LIMIT %s OFFSET %s" in pool.connection_mock.query
    assert pool.connection_mock.params == (role, user_id, 7, 2)


@pytest.mark.asyncio
async def test_get_report_requires_authentication():
    response = await _get_report()

    assert response.status_code == 401


@pytest.mark.asyncio
async def test_member_can_access_report_for_a_member_repository(monkeypatch):
    pool = _Pool(_report_row(has_access=True))
    monkeypatch.setattr(main, "_db", pool)
    monkeypatch.setitem(
        main.app.dependency_overrides,
        get_current_user,
        lambda: {"id": "member-id", "platform_role": "member"},
    )

    response = await _get_report()

    assert response.status_code == 200
    assert response.json() == {
        "id": "report-1",
        "repo_id": 17,
        "pr_number": 42,
        "commit_sha": "commit-sha",
        "status": "completed",
        "execution_time_ms": 123,
        "created_at": "created-at",
        "repo_name": "owner/repo",
        "vulnerabilities": [],
        "performance_issues": [],
        "diff": "diff content",
        "generated_tests": "generated tests",
    }
    assert "repository_memberships rm" in pool.connection_mock.query
    assert "rm.repository_id = r.repo_id" in pool.connection_mock.query
    assert "rm.user_id = %s" in pool.connection_mock.query
    assert pool.connection_mock.params == ("member", "member-id", "report-1")


@pytest.mark.asyncio
async def test_member_getting_another_repositories_report_receives_403(monkeypatch):
    pool = _Pool(_report_row(has_access=False))
    monkeypatch.setattr(main, "_db", pool)
    monkeypatch.setitem(
        main.app.dependency_overrides,
        get_current_user,
        lambda: {"id": "member-id", "platform_role": "member"},
    )

    response = await _get_report()

    assert response.status_code == 403


@pytest.mark.asyncio
async def test_admin_can_access_report_without_repository_membership(monkeypatch):
    pool = _Pool(_report_row(has_access=True))
    monkeypatch.setattr(main, "_db", pool)
    monkeypatch.setitem(
        main.app.dependency_overrides,
        get_current_user,
        lambda: {"id": "admin-id", "platform_role": "admin"},
    )

    response = await _get_report()

    assert response.status_code == 200
    assert response.json()["id"] == "report-1"
    assert "WHEN %s = 'admin' THEN TRUE" in pool.connection_mock.query
    assert pool.connection_mock.params == ("admin", "admin-id", "report-1")


@pytest.mark.asyncio
async def test_get_report_returns_404_when_report_does_not_exist(monkeypatch):
    pool = _Pool()
    monkeypatch.setattr(main, "_db", pool)
    monkeypatch.setitem(
        main.app.dependency_overrides,
        get_current_user,
        lambda: {"id": "member-id", "platform_role": "member"},
    )

    response = await _get_report()

    assert response.status_code == 404


@pytest.mark.asyncio
async def test_list_repositories_requires_authentication():
    response = await _get_repositories()

    assert response.status_code == 401


@pytest.mark.asyncio
async def test_member_sees_only_repositories_they_belong_to(monkeypatch):
    pool = _Pool(
        rows=[
            (17, 987654, "owner/repo", "main", True, "created-at", 2, "completed")
        ]
    )
    monkeypatch.setattr(main, "_db", pool)
    monkeypatch.setitem(
        main.app.dependency_overrides,
        get_current_user,
        lambda: {"id": "member-id", "platform_role": "member"},
    )

    response = await _get_repositories()

    assert response.status_code == 200
    assert response.json() == [
        {
            "id": 17,
            "github_repo_id": 987654,
            "full_name": "owner/repo",
            "default_branch": "main",
            "is_active": True,
            "created_at": "created-at",
            "report_count": 2,
            "last_status": "completed",
        }
    ]
    assert "repository_memberships rm" in pool.connection_mock.query
    assert "rm.repository_id = repo.id" in pool.connection_mock.query
    assert "rm.user_id = %s" in pool.connection_mock.query
    assert "ORDER BY repo.updated_at DESC" in pool.connection_mock.query
    assert pool.connection_mock.params == ("member", "member-id")


@pytest.mark.asyncio
async def test_admin_sees_all_repositories(monkeypatch):
    pool = _Pool(
        rows=[
            (17, 987654, "owner/repo", "main", True, "created-at", 2, "completed"),
            (18, 123456, "another/repo", "trunk", False, "created-at", 0, None),
        ]
    )
    monkeypatch.setattr(main, "_db", pool)
    monkeypatch.setitem(
        main.app.dependency_overrides,
        get_current_user,
        lambda: {"id": "admin-id", "platform_role": "admin"},
    )

    response = await _get_repositories()

    assert response.status_code == 200
    assert [repository["id"] for repository in response.json()] == [17, 18]
    assert "WHERE %s = 'admin'" in pool.connection_mock.query
    assert pool.connection_mock.params == ("admin", "admin-id")


@pytest.mark.asyncio
async def test_list_rules_requires_authentication():
    response = await _get_rules()

    assert response.status_code == 401


@pytest.mark.asyncio
async def test_member_can_list_rules_with_existing_pagination(monkeypatch):
    pool = _Pool(
        rows=[
            (12, "Security rule", "OWASP", "Rule content", True, "created-at")
        ]
    )
    monkeypatch.setattr(main, "_db", pool)
    monkeypatch.setitem(
        main.app.dependency_overrides,
        get_current_user,
        lambda: {"id": "member-id", "platform_role": "member"},
    )

    response = await _get_rules()

    assert response.status_code == 200
    assert response.json() == [
        {
            "id": 12,
            "rule_title": "Security rule",
            "category": "OWASP",
            "content": "Rule content",
            "has_embedding": True,
            "created_at": "created-at",
        }
    ]
    assert "ORDER BY id LIMIT %s OFFSET %s" in pool.connection_mock.query
    assert pool.connection_mock.params == (5, 2)


@pytest.mark.asyncio
async def test_admin_can_list_rules(monkeypatch):
    pool = _Pool(
        rows=[
            (12, "Security rule", "OWASP", "Rule content", True, "created-at")
        ]
    )
    monkeypatch.setattr(main, "_db", pool)
    monkeypatch.setitem(
        main.app.dependency_overrides,
        get_current_user,
        lambda: {"id": "admin-id", "platform_role": "admin"},
    )

    response = await _get_rules()

    assert response.status_code == 200
    assert response.json()[0]["id"] == 12
    assert pool.connection_mock.params == (5, 2)


@pytest.mark.asyncio
async def test_create_rule_requires_authentication():
    response = await _post_rule()

    assert response.status_code == 401


@pytest.mark.asyncio
async def test_member_cannot_create_rules(monkeypatch):
    monkeypatch.setattr(main, "_db", None)
    monkeypatch.setitem(
        main.app.dependency_overrides,
        get_current_user,
        lambda: {"id": "member-id", "platform_role": "member"},
    )

    response = await _post_rule()

    assert response.status_code == 403


@pytest.mark.asyncio
async def test_admin_can_create_rules(monkeypatch):
    pool = _Pool(row=(31, "New rule", "Custom Policy", "Rule content"))
    monkeypatch.setattr(main, "_db", pool)
    monkeypatch.setitem(
        main.app.dependency_overrides,
        get_current_user,
        lambda: {"id": "admin-id", "platform_role": "admin"},
    )
    from app import llm

    class _GeminiClient:
        def embed(self, content: str) -> list[float]:
            assert content == "Rule content"
            return [0.1, -0.2]

    monkeypatch.setattr(llm, "GeminiClient", _GeminiClient)

    response = await _post_rule()

    assert response.status_code == 201
    assert response.json() == {
        "id": 31,
        "rule_title": "New rule",
        "category": "Custom Policy",
        "content": "Rule content",
        "has_embedding": True,
        "created_at": None,
    }
    assert "INSERT INTO security_rules" in pool.connection_mock.query
    assert pool.connection_mock.params == (
        "New rule",
        "Custom Policy",
        "Rule content",
        "[0.1,-0.2]",
    )


@pytest.mark.asyncio
async def test_rag_search_requires_authentication():
    response = await _post_rag_search()

    assert response.status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("role", "user_id"),
    [("member", "member-id"), ("admin", "admin-id")],
)
async def test_authenticated_members_and_admins_can_search_rules(
    monkeypatch,
    role: str,
    user_id: str,
):
    pool = _Pool()
    monkeypatch.setattr(main, "_db", pool)
    monkeypatch.setitem(
        main.app.dependency_overrides,
        get_current_user,
        lambda: {"id": user_id, "platform_role": role},
    )
    from app import llm

    class _GeminiClient:
        def embed(self, query: str) -> list[float]:
            assert query == "security query"
            return [0.1, 0.2]

    monkeypatch.setattr(llm, "GeminiClient", _GeminiClient)
    search_calls = []

    def search_security_rules(embedding: list[float], *, limit: int) -> list[dict]:
        search_calls.append((embedding, limit))
        return [{"id": 8, "rule_title": "Relevant rule"}]

    monkeypatch.setattr(main.db, "search_security_rules", search_security_rules)

    response = await _post_rag_search()

    assert response.status_code == 200
    assert response.json() == [{"id": 8, "rule_title": "Relevant rule"}]
    assert search_calls == [([0.1, 0.2], 4)]


@pytest.mark.asyncio
async def test_settings_requires_authentication():
    response = await _get_settings()

    assert response.status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("role", "user_id"),
    [("member", "member-id"), ("admin", "admin-id")],
)
async def test_authenticated_members_and_admins_can_read_settings(
    monkeypatch,
    role: str,
    user_id: str,
):
    monkeypatch.setenv("GITHUB_APP_ID", "test-app-id")
    monkeypatch.setenv("GITHUB_APP_PRIVATE_KEY", "test-private-key")
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setitem(
        main.app.dependency_overrides,
        get_current_user,
        lambda: {"id": user_id, "platform_role": role},
    )

    response = await _get_settings()

    assert response.status_code == 200
    assert response.json() == {
        "github_app_configured": True,
        "github_app_id": "test-app-id",
        "gemini_configured": True,
        "agent_status": "ready",
    }


@pytest.mark.asyncio
async def test_metrics_requires_authentication(monkeypatch):
    redis_client = _MetricsRedis()
    monkeypatch.setattr(main, "_redis_client", redis_client)

    response = await _get_metrics()

    assert response.status_code == 401
    assert redis_client.calls == []


@pytest.mark.asyncio
async def test_member_cannot_access_metrics_or_trigger_redis_calls(monkeypatch):
    redis_client = _MetricsRedis()
    monkeypatch.setattr(main, "_redis_client", redis_client)
    monkeypatch.setitem(
        main.app.dependency_overrides,
        get_current_user,
        lambda: {"id": "member-id", "platform_role": "member"},
    )

    response = await _get_metrics()

    assert response.status_code == 403
    assert redis_client.calls == []


@pytest.mark.asyncio
async def test_admin_can_access_metrics(monkeypatch):
    redis_client = _MetricsRedis()
    monkeypatch.setattr(main, "_redis_client", redis_client)
    monkeypatch.setitem(
        main.app.dependency_overrides,
        get_current_user,
        lambda: {"id": "admin-id", "platform_role": "admin"},
    )

    response = await _get_metrics()

    assert response.status_code == 200
    assert response.json() == {
        "pr_queue_depth": 4,
        "pr_dlq_depth": 2,
        "active_sessions": 2,
    }
    assert redis_client.calls == [
        ("llen", "pr:queue"),
        ("llen", "pr:dlq"),
        ("scan_iter", "agent:session:*"),
    ]
