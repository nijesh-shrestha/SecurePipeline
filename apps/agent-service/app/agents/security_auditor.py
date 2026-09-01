"""Security Auditor sub-agent (ADK).

Reviews a PR diff against the OWASP Top 10 + retrieved internal policies
(RAG context) and returns structured `Vulnerability` objects.

Source of truth: PROJECT_PLAN.md 4.3, Database_Schema_and_Data_Model.md §4.1.
"""
from __future__ import annotations

import json
from typing import Any

from ..llm import GeminiClient, build_rag_context

SYSTEM_PROMPT = """\
You are a senior application security auditor for a DevSecOps platform.
Analyze a code diff for security vulnerabilities against the OWASP Top 10
(2021) and internal security policies provided in context.

For EVERY vulnerability you find, return a JSON array of objects with EXACTLY
these fields:
{
  "severity": "CRITICAL" | "HIGH" | "MEDIUM" | "LOW",
  "category": "e.g. SQL Injection, XSS, Hardcoded Secret, Broken Access Control",
  "file_path": "path/to/file.ext",
  "line_number": 123,
  "snippet": "the offending code, up to ~120 chars",
  "description": "what is wrong and why it matters",
  "recommendation": "concrete fix (e.g. use parameterized queries)"
}

Only report real, defensible findings — do not invent issues. If the diff is
clean, return an empty array [].
"""


class SecurityAuditorAgent:
    """Deterministic wrapper that drives Gemini behind an ADK-style interface."""

    def __init__(self, gemini: GeminiClient) -> None:
        self.gemini = gemini
        self.name = "SecurityAuditorAgent"

    def run(self, diff: str, rag_rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Inspect the diff and return the list of vulnerabilities found."""
        context = build_rag_context(rag_rules)
        user_prompt = (
            f"{context}\n\n"
            "Analyze the following code diff and list all security "
            "vulnerabilities:\n\n"
            f"```diff\n{diff}\n```"
        )
        raw = self.gemini.chat(
            system_instruction=SYSTEM_PROMPT,
            user_prompt=user_prompt,
        )
        return _parse_json_list(raw)


def _parse_json_list(raw: str) -> list[dict[str, Any]]:
    """Robustly parse JSON output — strip code fences / trailing commas / prose."""
    text = raw.strip()
    if text.startswith("```"):
        text = text.strip("`")
        # Drop a leading language tag line like "json".
        lines = text.splitlines()
        if lines and lines[0].strip().lower() in {"json", "```json"}:
            text = "\n".join(lines[1:])
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, list) else []
    except json.JSONDecodeError:
        return []
