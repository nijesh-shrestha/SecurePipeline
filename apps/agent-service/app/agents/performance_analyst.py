"""Performance Analyst sub-agent (ADK).

Reviews a PR diff for performance anti-patterns: O(N²) loops, missing
indexes, sync calls inside async code, and memory leaks.

Source of truth: PROJECT_PLAN.md 4.4, Database_Schema_and_Data_Model.md §4.1
(PerformanceIssue shape).
"""
from __future__ import annotations

import json
from typing import Any

from ..llm import GeminiClient

SYSTEM_PROMPT = """\
You are a senior performance engineer for a DevSecOps platform.

Analyze a code diff for performance issues. Focus on:
- O(N^2) or worse algorithmic complexity (nested loops over the same data)
- Missing database indexes implied by queries/ORDER BY/GROUP BY columns
- Synchronous/blocking calls inside async functions (stalling the event loop)
- Memory leaks (unbounded caches, orphaned listeners, growing collections)

Return ONLY a valid JSON object with this exact structure:
{
  "issues": [
    {
      "severity": "CRITICAL",
      "kind": "O(N^2)",
      "file_path": "path/to/file.ext",
      "line_number": 123,
      "snippet": "the offending code, up to ~120 chars",
      "description": "what is wrong and why it matters",
      "recommendation": "concrete fix"
    }
  ]
}

Allowed severity values: CRITICAL, HIGH, MEDIUM, LOW.
Allowed kind values: O(N^2), MISSING_INDEX, SYNC_IN_ASYNC, MEMORY_LEAK, other.

Every issue must contain exactly these fields:
severity, kind, file_path, line_number, snippet, description, recommendation.

Only report defensible findings. Do not invent performance problems.

If the diff is clean, return:
{"issues": []}

Do not return a top-level JSON array.
Do not wrap the JSON in Markdown code fences.
"""


class PerformanceAnalystAgent:
    def __init__(self, gemini: GeminiClient) -> None:
        self.gemini = gemini
        self.name = "PerformanceAnalystAgent"

    def run(self, diff: str) -> list[dict[str, Any]]:
        user_prompt = (
            "Analyze the following code diff for performance issues:\n\n"
            f"```diff\n{diff}\n```"
        )

        raw = self.gemini.chat(
            system_instruction=SYSTEM_PROMPT,
            user_prompt=user_prompt,
        )

        return _parse_json_list(raw)


def _parse_json_list(raw: str) -> list[dict[str, Any]]:
    text = raw.strip()

    # Remove Markdown code fences if the model includes them.
    if text.startswith("```"):
        lines = text.splitlines()

        if lines and lines[0].strip().startswith("```"):
            lines = lines[1:]

        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]

        text = "\n".join(lines).strip()

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"Performance Analyst returned invalid JSON: {exc}"
        ) from exc

    if isinstance(parsed, list):
        issues = parsed
    elif isinstance(parsed, dict):
        issues = parsed.get("issues")
    else:
        raise ValueError(
            "Performance Analyst response must be a JSON array or object."
        )

    if not isinstance(issues, list):
        raise ValueError(
            "Performance Analyst response must contain an 'issues' array."
        )

    if not all(isinstance(issue, dict) for issue in issues):
        raise ValueError(
            "Every performance issue must be a JSON object."
        )

    return issues