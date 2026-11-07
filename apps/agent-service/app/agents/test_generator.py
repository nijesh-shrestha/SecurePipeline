"""Unit Test Generator sub-agent (ADK).

Analyzes a PR diff and generates unit tests for the modified or added
functions, in the language/framework of the changed files (pytest, jest, Go).

Source of truth: PROJECT_PLAN.md 4.5.
"""
from __future__ import annotations

from ..llm import GeminiClient

SYSTEM_PROMPT = """\
You are a senior test engineer for a DevSecOps platform.
Given a code diff, generate focused unit tests for the modified or added
functions. Match the language and test framework of the changed files
(pytest for Python, jest for TypeScript/JS, Go's testing package for Go).

Cover: happy path, key edge cases, and any security/perf-relevant inputs.

Return a single JSON object:
{"generated_tests": "<the full test code as a string>"}

If there is nothing testable, return {"generated_tests": ""}.
Do not include markdown code fences inside the JSON string value.
"""


class UnitTestGeneratorAgent:
    def __init__(self, gemini: GeminiClient) -> None:
        self.gemini = gemini
        self.name = "UnitTestGeneratorAgent"

    def run(self, diff: str) -> str:
        user_prompt = (
            "Generate unit tests for the functions changed in this diff:\n\n"
            f"```diff\n{diff}\n```"
        )
        raw = self.gemini.chat(
            system_instruction=SYSTEM_PROMPT,
            user_prompt=user_prompt,
        )
        return _extract_tests(raw)


def _extract_tests(raw: str) -> str:
    """Extract generated test code from the JSON response."""
    import json

    text = raw.strip()

    if text.startswith("```"):
        lines = text.splitlines()

        if lines and lines[0].strip().startswith("```"):
            lines = lines[1:]

        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]

        text = "\n".join(lines).strip()

    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"Test Generator returned invalid JSON: {exc}"
        ) from exc

    if not isinstance(obj, dict):
        raise ValueError("Test Generator response must be a JSON object.")

    generated_tests = obj.get("generated_tests")

    if not isinstance(generated_tests, str):
        raise ValueError(
            "Test Generator response must contain a string 'generated_tests' field."
        )

    return generated_tests
