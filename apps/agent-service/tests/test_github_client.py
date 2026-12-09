"""Unit tests for the GitHub client comment builders and repo parsing."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.github_client import RepoRef, build_comment_messages


def test_repo_ref_split():
    ref = RepoRef.from_full_name("enterprise/payment-service")
    assert ref.owner == "enterprise"
    assert ref.repo == "payment-service"


def test_build_comment_messages_shapes():
    vuls = [
        {
            "severity": "HIGH",
            "category": "SQL Injection",
            "file_path": "src/db.py",
            "line_number": 10,
            "description": "unsafe query",
            "recommendation": "parameterize it",
        }
    ]
    perf = [
        {
            "severity": "MEDIUM",
            "kind": "O(N^2)",
            "file_path": "src/loop.py",
            "line_number": 3,
            "description": "nested loop",
            "recommendation": "use a set",
        }
    ]
    comments = build_comment_messages(vuls, perf)
    assert len(comments) == 2
    assert comments[0]["path"] == "src/db.py"
    assert comments[0]["line"] == 10
    assert comments[0]["side"] == "RIGHT"
    assert "SQL Injection" in comments[0]["body"]
    assert comments[1]["path"] == "src/loop.py"
