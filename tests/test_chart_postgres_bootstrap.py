"""Regression tests for PostgreSQL cold-start and bootstrap chart settings.

These tests render the Helm chart (when ``helm`` is available) and assert the
operational contracts that are easy to break without any Kubernetes cluster:

* fresh local-path/hostPath PVCs get their data directory fixed to uid/gid
  999 before the non-root PostgreSQL container starts;
* the bootstrap wait performs an authenticated PostgreSQL query instead of the
  unauthenticated ``pg_isready`` probe;
* the hook ordering in NOTES.txt matches the Job annotations;
* the bootstrap/migration timeout budgets stay consistent with Helm's default
  5-minute hook timeout.

Run with:  pytest tests/test_chart_postgres_bootstrap.py -q
"""

from __future__ import annotations

import pathlib
import shutil
import subprocess
from typing import Any

import pytest
import yaml

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
CHART_DIR = REPO_ROOT / "charts" / "securepipeline"
VALUES_FILE = CHART_DIR / "values.yaml"
NOTES_FILE = CHART_DIR / "templates" / "NOTES.txt"
PROVISION_SCRIPT = CHART_DIR / "files" / "create-app-role.sh"

# Helm 3 install/upgrade default timeout is 5 minutes (300s). The chart's Job
# deadline must leave margin for scheduling and hook cleanup so operators get
# the real bootstrap failure instead of a Helm timeout.
HELM_DEFAULT_TIMEOUT_SECONDS = 300


@pytest.fixture(scope="module")
def helm() -> str:
    binary = shutil.which("helm")
    if binary is None:
        pytest.skip("helm is not installed (chart rendering test)")
    return binary


@pytest.fixture(scope="module")
def rendered_docs(helm: str) -> list[dict[str, Any]]:
    result = subprocess.run(
        [
            helm,
            "template",
            "securepipeline",
            str(CHART_DIR),
            "-n",
            "devsecops",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, (
        f"helm template failed\n--- stdout ---\n{result.stdout}\n"
        f"--- stderr ---\n{result.stderr}"
    )
    docs = [doc for doc in yaml.safe_load_all(result.stdout) if doc]
    assert docs, "helm template rendered zero documents"
    return docs


def _find_doc(
    docs: list[dict[str, Any]], kind: str, name_suffix: str
) -> dict[str, Any]:
    matches = [
        doc
        for doc in docs
        if doc.get("kind") == kind
        and doc.get("metadata", {}).get("name", "").endswith(name_suffix)
    ]
    assert len(matches) == 1, f"expected one {kind} ending in {name_suffix!r}, got {len(matches)}"
    return matches[0]


def _env_map(container: dict[str, Any]) -> dict[str, str]:
    return {item["name"]: str(item.get("value", "")) for item in container.get("env", [])}


def test_fresh_pvc_gets_owner_fixed_before_postgres_starts(
    rendered_docs: list[dict[str, Any]],
) -> None:
    statefulset = _find_doc(rendered_docs, "StatefulSet", "-postgres")
    pod_spec = statefulset["spec"]["template"]["spec"]

    # The main server still runs as the non-root postgres account.
    pod_security = pod_spec["securityContext"]
    assert pod_security["runAsNonRoot"] is True
    assert pod_security["runAsUser"] == 999
    assert pod_security["runAsGroup"] == 999
    assert pod_security["fsGroup"] == 999

    containers = pod_spec["containers"]
    assert [c["name"] for c in containers] == ["postgres"]
    postgres = containers[0]
    assert postgres["securityContext"]["readOnlyRootFilesystem"] is True
    assert postgres["securityContext"]["capabilities"]["drop"] == ["ALL"]
    assert "add" not in postgres["securityContext"]["capabilities"]
    assert postgres["securityContext"].get("runAsUser") in (None, 999)

    # A root init container fixes ownership of a fresh local-path/hostPath PVC.
    init_containers = pod_spec.get("initContainers") or []
    assert len(init_containers) == 1, "postgres must have one data-dir preparation initContainer"
    init = init_containers[0]
    assert init["name"] == "prepare-data-directory"
    assert init["image"] == postgres["image"]
    assert init["image"].startswith("docker.io/pgvector/pgvector:0.8.6-pg16@sha256:")

    security = init["securityContext"]
    assert security["runAsUser"] == 0
    assert security["runAsGroup"] == 0
    assert security["runAsNonRoot"] is False
    assert security["allowPrivilegeEscalation"] is False
    assert security["readOnlyRootFilesystem"] is True
    assert security["capabilities"]["drop"] == ["ALL"]
    added = set(security["capabilities"]["add"])
    assert {"CHOWN", "FOWNER"} <= added
    assert added <= {"CHOWN", "FOWNER", "DAC_OVERRIDE"}

    command = " ".join(str(part) for part in init["command"])
    assert "mkdir -p /var/lib/postgresql/data/pgdata" in command
    assert "chown 999:999 /var/lib/postgresql/data/pgdata" in command
    assert "chmod 0700 /var/lib/postgresql/data/pgdata" in command

    mounts = {mount["name"]: mount for mount in init["volumeMounts"]}
    # Mount the volume root so pgdata can be created on a brand-new PVC.
    assert mounts["data"]["mountPath"] == "/var/lib/postgresql/data"
    assert "subPath" not in mounts["data"]
    assert init.get("resources"), "init container must keep resource requests/limits"


def test_bootstrap_wait_uses_authenticated_psql_query(
    rendered_docs: list[dict[str, Any]],
) -> None:
    script = PROVISION_SCRIPT.read_text(encoding="utf-8")
    command_lines = [
        line for line in script.splitlines() if not line.lstrip().startswith("#")
    ]

    assert not any("pg_isready" in line for line in command_lines), (
        "the bootstrap wait must authenticate; pg_isready accepts any password"
    )
    assert "--command='SELECT 1'" in script
    assert "PostgreSQL rejected authentication" in script

    configmap = _find_doc(rendered_docs, "ConfigMap", "-postgres-init")
    assert "create-app-role.sh" in configmap["data"]
    assert "--command='SELECT 1'" in configmap["data"]["create-app-role.sh"]


def test_notes_reports_post_install_post_upgrade_hook(
    rendered_docs: list[dict[str, Any]],
) -> None:
    notes = NOTES_FILE.read_text(encoding="utf-8")
    assert "(post-install/post-upgrade)" in notes
    assert "pre-install/pre-upgrade" not in notes

    job = _find_doc(rendered_docs, "Job", "-postgres-bootstrap")
    assert job["metadata"]["annotations"]["helm.sh/hook"] == "post-install,post-upgrade"


def test_bootstrap_and_migration_timeout_budgets_are_consistent(
    rendered_docs: list[dict[str, Any]],
) -> None:
    values = yaml.safe_load(VALUES_FILE.read_text(encoding="utf-8"))
    bootstrap = values["postgres"]["bootstrap"]
    migrations = values["agentService"]["migrations"]

    total_budget = bootstrap["activeDeadlineSeconds"]
    assert bootstrap["waitSeconds"] < total_budget
    assert bootstrap["retryIntervalSeconds"] > 0
    assert bootstrap["waitSeconds"] > bootstrap["retryIntervalSeconds"]
    assert total_budget <= HELM_DEFAULT_TIMEOUT_SECONDS - 30, (
        "the Job deadline must leave margin inside Helm's default 5-minute hook timeout"
    )
    assert migrations["waitSeconds"] > total_budget, (
        "migrations must wait longer than the full bootstrap Job budget"
    )
    assert migrations["retryIntervalSeconds"] > 0

    job = _find_doc(rendered_docs, "Job", "-postgres-bootstrap")
    assert job["spec"]["activeDeadlineSeconds"] == total_budget
    assert job["spec"]["backoffLimit"] == bootstrap["backoffLimit"]
    job_container = job["spec"]["template"]["spec"]["containers"][0]
    job_env = _env_map(job_container)
    assert job_env["BOOTSTRAP_WAIT_SECONDS"] == str(bootstrap["waitSeconds"])
    assert job_env["BOOTSTRAP_RETRY_SECONDS"] == str(bootstrap["retryIntervalSeconds"])

    deployment = _find_doc(rendered_docs, "Deployment", "-agent")
    migration_init = deployment["spec"]["template"]["spec"]["initContainers"][0]
    assert migration_init["name"] == "apply-database-migrations"
    migration_env = _env_map(migration_init)
    assert migration_env["MIGRATION_WAIT_SECONDS"] == str(migrations["waitSeconds"])
    assert migration_env["MIGRATION_RETRY_INTERVAL_SECONDS"] == str(
        migrations["retryIntervalSeconds"]
    )
