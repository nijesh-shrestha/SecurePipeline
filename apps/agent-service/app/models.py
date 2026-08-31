"""Pydantic models mirroring `Database_Schema_and_Data_Model.md` §4.

These are the JSONB contracts that the ADK agents produce and the dashboard
consumes, so keep field names/values in lock-step with the TS types in
`apps/gateway/src/types.ts`.
"""
from __future__ import annotations

import enum
from datetime import datetime
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, Field


class Severity(str, enum.Enum):
    CRITICAL = "CRITICAL"
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


class Vulnerability(BaseModel):
    """A single finding from the security auditor agent (DB spec §4.1)."""

    id: str  # e.g. "SEC-001"
    severity: Severity
    category: str  # e.g. "SQL Injection"
    file_path: str  # e.g. "src/controllers/user.py"
    line_number: int
    snippet: str
    matched_rule_id: Optional[int] = None  # FK -> security_rules.id
    description: str = ""
    recommendation: str = ""


class PerformanceIssue(BaseModel):
    """A single performance finding from the performance analyst agent."""

    id: str
    severity: Severity = Severity.MEDIUM
    kind: str  # e.g. "O(N^2)", "MISSING_INDEX", "SYNC_IN_ASYNC", "MEMORY_LEAK"
    file_path: str
    line_number: int
    snippet: str = ""
    description: str
    recommendation: str = ""


class ReviewReportModel(BaseModel):
    """Row shape of the `review_reports` table (DB spec §4.2)."""

    id: UUID
    repo_id: int
    pr_number: int
    commit_sha: str
    status: str = Field(default="PENDING")  # PENDING, IN_PROGRESS, COMPLETED, FAILED
    vulnerabilities: list[dict] = Field(default_factory=list)
    performance_issues: list[dict] = Field(default_factory=list)
    generated_tests: Optional[str] = None
    execution_time_ms: Optional[int] = None
    created_at: datetime