"""ADK orchestrator for the PR-review pipeline.

Composes the three sub-agents (Security Auditor, Performance Analyst, Unit
Test Generator) behind a single ``run_pr_review`` entrypoint, and provides the
custom ``search_security_rules`` RAG Tool used to inject internal/OWASP
policies into the security auditor's context.

Design note (per the ADK instability risk in PROJECT_PLAN.md): the sub-agents
implement a stable ``run(diff, ...) -> structured`` interface, so this module
is a thin orchestration seam. Google ADK's ``LlmAgent``/``Agent`` wrappers can
be layered on top without changing agent implementations.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .agents import (
    PerformanceAnalystAgent,
    SecurityAuditorAgent,
    UnitTestGeneratorAgent,
)
from .db import search_security_rules
from .llm import GeminiClient


@dataclass
class ReviewResult:
    """Aggregated output of a single PR review run."""

    vulnerabilities: list[dict[str, Any]] = field(default_factory=list)
    performance_issues: list[dict[str, Any]] = field(default_factory=list)
    generated_tests: str = ""


class OrchestratorAgent:
    """Top-level orchestrator driving the three sub-agents for one PR."""

    def __init__(
        self, gemini: GeminiClient, rag_limit: int = 3, rag_threshold: float = 0.75
    ):
        self.gemini = gemini
        self.rag_limit = rag_limit
        self.rag_threshold = rag_threshold
        self.security = SecurityAuditorAgent(gemini)
        self.performance = PerformanceAnalystAgent(gemini)
        self.tests = UnitTestGeneratorAgent(gemini)

    # --- RAG Tool ---------------------------------------------------------
    def search_security_rules(
        self, query_embedding: list[float]
    ) -> list[dict[str, Any]]:
        """ADK Tool binding: query pgvector for relevant security policies.

        Mirrors Database_Schema_and_Data_Model.md §5 (cosine similarity over
        the HNSW index, threshold + top-K).
        """
        return search_security_rules(
            query_embedding,
            limit=self.rag_limit,
            threshold=self.rag_threshold,
        )

    # --- Pipeline ---------------------------------------------------------
    def run_pr_review(self, diff: str) -> ReviewResult:
        """Run the full agent team over a PR diff and aggregate results."""
        # 1. Security: embed the diff, pull matching rules via RAG, audit.
        diff_embedding = self.gemini.embed(diff)
        rules = self.search_security_rules(diff_embedding)
        vulnerabilities = self.security.run(diff, rules)

        # 2. Performance analysis (no RAG context needed).
        performance_issues = self.performance.run(diff)

        # 3. Unit test generation.
        generated_tests = self.tests.run(diff)

        return ReviewResult(
            vulnerabilities=vulnerabilities,
            performance_issues=performance_issues,
            generated_tests=generated_tests,
        )
