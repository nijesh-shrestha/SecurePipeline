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

Return ONLY a valid JSON object with this exact structure:

{
  "vulnerabilities": [
    {
      "severity": "CRITICAL",
      "category": "SQL Injection",
      "file_path": "path/to/file.ext",
      "line_number": 123,
      "snippet": "the offending code, up to ~120 chars",
      "description": "what is wrong and why it matters",
      "recommendation": "concrete fix"
    }
  ]
}

Rules:
- The root must always be a JSON object.
- The object must contain the "vulnerabilities" array.
- Every vulnerability must contain exactly the seven specified fields.
- Severity must be CRITICAL, HIGH, MEDIUM, or LOW.
- Only report real, defensible findings.
- Do not invent issues.
- If the diff is clean, return:
  {"vulnerabilities": []}
- Do not include Markdown fences or explanatory text.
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
    """Parse Groq JSON object and extract vulnerability list."""

    text = raw.strip()

    if text.startswith("```"):
        lines = text.splitlines()

        if lines and lines[0].startswith("```"):
            lines = lines[1:]

        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]

        text = "\n".join(lines).strip()

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"Security auditor returned invalid JSON: {exc}"
        ) from exc

    if isinstance(parsed, list):
        vulnerabilities = parsed
    elif isinstance(parsed, dict):
        vulnerabilities = parsed.get("vulnerabilities")
    else:
        raise ValueError(
            "Security auditor response must be a JSON array or object"
        )

    if not isinstance(vulnerabilities, list):
        raise ValueError(
            "Missing or invalid 'vulnerabilities' array"
        )

    if not all(isinstance(item, dict) for item in vulnerabilities):
        raise ValueError(
            "Each vulnerability must be a JSON object"
        )

    return vulnerabilities
