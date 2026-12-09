"""Unit tests for agent JSON parsing and the orchestrator wiring.

These mock the Gemini client so no external credentials are required.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agents.performance_analyst import _parse_json_list as parse_perf
from app.agents.security_auditor import _parse_json_list as parse_sec
from app.agents.test_generator import _extract_tests


def test_security_output_parse_handles_fenced_json():
    raw = """```json
    {
        "vulnerabilities": [
            {
                "severity": "HIGH",
                "category": "SQL Injection",
                "file_path": "a.py",
                "line_number": 3,
                "description": "bad",
                "recommendation": "fix"
            }
        ]
    }
    ```"""

    out = parse_sec(raw)

    assert isinstance(out, list)
    assert out[0]["severity"] == "HIGH"
    assert out[0]["file_path"] == "a.py"


def test_security_output_parse_empty():
    assert parse_sec('{"vulnerabilities": []}') == []


def test_perf_output_parse():
    raw = """{
        "issues": [
            {
                "severity": "MEDIUM",
                "kind": "O(N^2)",
                "file_path": "b.ts",
                "line_number": 5,
                "description": "x",
                "recommendation": "y"
            }
        ]
    }"""

    out = parse_perf(raw)

    assert out[0]["kind"] == "O(N^2)"


def test_test_generator_extract():
    raw = '{"generated_tests": "def test_x():\\n    assert 1 == 1"}'
    assert "def test_x()" in _extract_tests(raw)


def test_orchestrator_runs_all_agents(monkeypatch):
    from app.llm import GeminiClient
    from app.orchestrator import OrchestratorAgent

    gemini = MagicMock(spec=GeminiClient)
    gemini.embed.return_value = [0.1] * 768

    orch = OrchestratorAgent(gemini)
    # Stub RAG + sub-agent outputs with light doubles.
    orch.search_security_rules = MagicMock(return_value=[])
    orch.security.run = MagicMock(
        return_value=[
            {
                "severity": "LOW",
                "category": "x",
                "file_path": "a",
                "line_number": 1,
                "description": "d",
                "recommendation": "r",
            }
        ]
    )
    orch.performance.run = MagicMock(return_value=[])
    orch.tests.run = MagicMock(return_value="def test(): pass")

    result = orch.run_pr_review("diff...")
    assert len(result.vulnerabilities) == 1
    assert result.generated_tests == "def test(): pass"
    gemini.embed.assert_called_once_with("diff...")
