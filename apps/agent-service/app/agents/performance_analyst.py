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

Return a JSON array of objects with EXACTLY these fields:
{
  "severity": "CRITICAL" | "HIGH" | "MEDIUM" | "LOW",
  "kind": "O(N^2)" | "MISSING_INDEX" | "SYNC_IN_ASYNC" | "MEMORY_LEAK" | "other",
  "file_path": "path/to/file.ext",
  "line_number": 123,
  "snippet": "the offending code, up to ~120 chars",
  "description": "what is wrong and why it matters",
  "recommendation": "concrete fix"
}

Only report defensible findings. If clean, return an empty array [].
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
    if text.startswith("```"):
        text = text.strip("`")
        lines = text.splitlines()
        if lines and lines[0].strip().lower() in {"json", "```json"}:
            text = "\n".join(lines[1:])
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, list) else []
    except json.JSONDecodeError:
        return []
