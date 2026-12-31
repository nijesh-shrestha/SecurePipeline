"""Regression tests for the Kubernetes NetworkPolicies.

These tests exist because the NetworkPolicies are the only place where "the
Gateway may talk to X" is written down, and nothing else in the build fails if
someone widens them. They encode two kinds of contract:

* **Security invariants** — default-deny stays in place, no workload except the
  Agent Service gets public egress, and no rule is port-unbounded.
* **Functional invariants** — every in-cluster hop the code actually performs is
  permitted. A policy that is too narrow is a production outage (the Gateway's
  Socket.io auth fails closed with "authentication_unavailable"), so the call
  graph in the source is asserted here too.

Run with:  pytest tests/test_network_policies.py -q
"""

from __future__ import annotations

import pathlib
import re
from typing import Any

import pytest
import yaml

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
POLICY_FILE = REPO_ROOT / "k8s" / "networkpolicy.yaml"
GATEWAY_SRC = REPO_ROOT / "apps" / "gateway" / "src"

# Every RFC1918 / loopback / link-local / CGNAT range that public egress must
# exclude. 169.254.0.0/16 covers the cloud metadata endpoint.
PRIVATE_RANGES = {
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "169.254.0.0/16",
    "100.64.0.0/10",
    "127.0.0.0/8",
}


def _documents() -> list[dict[str, Any]]:
    docs = [d for d in yaml.safe_load_all(POLICY_FILE.read_text(encoding="utf-8")) if d]
    assert docs, "networkpolicy.yaml parsed to zero documents"
    return docs


@pytest.fixture(scope="module")
def policies() -> dict[str, dict[str, Any]]:
    return {d["metadata"]["name"]: d for d in _documents()}


def _component(policy: dict[str, Any]) -> str | None:
    return policy["spec"]["podSelector"].get("matchLabels", {}).get(
        "app.kubernetes.io/component"
    )


def _targets(rule: dict[str, Any]) -> set[str]:
    """Pod-selector peers of one egress/ingress rule (ipBlock peers excluded)."""
    peers: set[str] = set()
    for peer in rule.get("to") or rule.get("from") or []:
        selector = (peer.get("podSelector") or {}).get("matchLabels") or {}
        component = selector.get("app.kubernetes.io/component")
        if component:
            peers.add(component)
    return peers


def _ports(rule: dict[str, Any]) -> set[tuple[str, int]]:
    return {
        (p.get("protocol", "TCP"), int(p["port"]))
        for p in rule.get("ports", [])
        if "port" in p
    }


def _ip_blocks(rule: dict[str, Any]) -> list[dict[str, Any]]:
    peers = rule.get("to") or rule.get("from") or []
    return [p["ipBlock"] for p in peers if "ipBlock" in p]


# ---------------------------------------------------------------------------
# Security invariants
# ---------------------------------------------------------------------------


def test_default_deny_still_covers_both_directions(
    policies: dict[str, dict[str, Any]],
) -> None:
    deny = policies["default-deny-all"]["spec"]

    assert deny["podSelector"] == {}, "default-deny must select every pod"
    assert set(deny["policyTypes"]) == {"Ingress", "Egress"}


def test_only_the_agent_service_has_public_egress(
    policies: dict[str, dict[str, Any]],
) -> None:
    """A public ipBlock on any other workload is an unreviewed exposure."""
    offenders = []
    for name, policy in policies.items():
        if "Egress" not in policy["spec"].get("policyTypes", []):
            continue
        if _component(policy) == "agent-service":
            continue
        for rule in policy["spec"].get("egress", []):
            for block in _ip_blocks(rule):
                offenders.append(f"{name} -> {block['cidr']}")

    assert not offenders, f"unexpected public egress: {offenders}"


def test_default_deny_and_public_egress_never_share_a_namespace_selector() -> None:
    """Sanity check that no policy opts a whole namespace into the internet."""
    for policy in _documents():
        if "Egress" not in policy["spec"].get("policyTypes", []):
            continue
        for rule in policy["spec"].get("egress", []):
            for peer in rule.get("to") or []:
                assert "namespaceSelector" not in peer or "ipBlock" not in peer


def test_agent_public_egress_excludes_all_private_and_metadata_ranges(
    policies: dict[str, dict[str, Any]],
) -> None:
    rules = policies["allow-agent-external-https"]["spec"]["egress"]
    blocks = [b for rule in rules for b in _ip_blocks(rule)]

    assert len(blocks) == 1, "agent public egress should be a single ipBlock"
    assert blocks[0]["cidr"] == "0.0.0.0/0"
    excluded = set(blocks[0]["except"])
    missing = PRIVATE_RANGES - excluded

    assert not missing, f"agent public egress can reach private ranges: {missing}"
    # The metadata endpoint lives in 169.254.0.0/16; excluded above, but assert
    # the intent explicitly so a future edit cannot quietly drop it.
    assert "169.254.0.0/16" in excluded


def test_public_egress_is_https_only(
    policies: dict[str, dict[str, Any]],
) -> None:
    for rule in policies["allow-agent-external-https"]["spec"]["egress"]:
        assert _ports(rule) == {("TCP", 443)}


def test_every_egress_rule_is_port_bounded(
    policies: dict[str, dict[str, Any]],
) -> None:
    """A rule without ports means "all ports"; that is never intended here."""
    unbounded = [
        name
        for name, policy in policies.items()
        for rule in policy["spec"].get("egress", [])
        if not rule.get("ports")
    ]

    assert not unbounded, f"egress rules without ports: {sorted(set(unbounded))}"


def test_every_ingress_rule_is_port_bounded(
    policies: dict[str, dict[str, Any]],
) -> None:
    unbounded = [
        name
        for name, policy in policies.items()
        for rule in policy["spec"].get("ingress", [])
        if not rule.get("ports")
    ]

    assert not unbounded, f"ingress rules without ports: {sorted(set(unbounded))}"


# ---------------------------------------------------------------------------
# Functional invariants — the moves the code actually makes
# ---------------------------------------------------------------------------


def test_gateway_can_reach_redis(
    policies: dict[str, dict[str, Any]],
) -> None:
    rules = policies["allow-gateway-egress"]["spec"]["egress"]

    assert ("redis", ("TCP", 6379)) in (
        (target, port) for rule in rules for target in _targets(rule) for port in _ports(rule)
    )


def test_gateway_can_reach_the_agent_service(
    policies: dict[str, dict[str, Any]],
) -> None:
    """The Gateway validates Socket.io sessions against the Agent Service.

    ``apps/gateway/src/socket.ts`` calls ``/api/v1/auth/me`` and
    ``/api/v1/auth/repositories/{id}/access``. If egress is not allowed the
    middleware rejects every socket with ``authentication_unavailable``.
    """
    egress = policies["allow-gateway-egress"]["spec"]["egress"]
    assert any(
        "agent-service" in _targets(rule) and ("TCP", 8000) in _ports(rule)
        for rule in egress
    ), "gateway has no egress rule for the agent service"

    # ...and the Agent's ingress side must accept it, otherwise the hop is still
    # blocked. Rules are unioned across policies.
    agent_ingress = [
        rule
        for policy in policies.values()
        if _component(policy) == "agent-service"
        and "Ingress" in policy["spec"].get("policyTypes", [])
        for rule in policy["spec"]["ingress"]
    ]
    assert any(
        "gateway" in _targets(rule) and ("TCP", 8000) in _ports(rule)
        for rule in agent_ingress
    ), "agent service ingress does not accept the gateway"


def test_web_can_reach_agent_and_gateway(
    policies: dict[str, dict[str, Any]],
) -> None:
    rules = policies["allow-web-egress"]["spec"]["egress"]
    pairs = {
        (target, port) for rule in rules for target in _targets(rule) for port in _ports(rule)
    }

    assert ("agent-service", ("TCP", 8000)) in pairs
    assert ("gateway", ("TCP", 4000)) in pairs


def test_agent_can_reach_redis_and_postgres(
    policies: dict[str, dict[str, Any]],
) -> None:
    rules = policies["allow-agent-egress"]["spec"]["egress"]
    pairs = {
        (target, port) for rule in rules for target in _targets(rule) for port in _ports(rule)
    }

    assert ("redis", ("TCP", 6379)) in pairs
    assert ("postgres", ("TCP", 5432)) in pairs


def test_dns_egress_is_available_to_every_pod(
    policies: dict[str, dict[str, Any]],
) -> None:
    """Without DNS egress the gateway cannot resolve the agent service name."""
    dns = policies["allow-dns-egress"]["spec"]

    assert dns["podSelector"] == {}
    ports = {
        (p["protocol"], int(p["port"])) for rule in dns["egress"] for p in rule["ports"]
    }
    assert ("UDP", 53) in ports and ("TCP", 53) in ports


def test_every_component_referenced_by_a_policy_exists_in_the_chart() -> None:
    """A typo in a selector silently produces a policy that matches nothing.

    The authoritative set of component labels comes from the chart templates
    themselves: literal ``app.kubernetes.io/component: <name>`` lines and the
    ``component`` arguments passed to the shared label helpers.
    """
    templates = REPO_ROOT / "charts" / "securepipeline" / "templates"
    chart_components: set[str] = set()
    for path in templates.glob("*.yaml"):
        text = path.read_text(encoding="utf-8")
        chart_components.update(
            re.findall(r"app\.kubernetes\.io/component:\s*([a-z][a-z-]*)\s*$",
                       text, flags=re.MULTILINE)
        )
        chart_components.update(re.findall(r'"component"\s+"([a-z][a-z-]*)"', text))

    assert "agent-service" in chart_components, "failed to read chart component labels"

    used = {_component(p) for p in _documents() if _component(p)}
    unknown = used - chart_components

    assert not unknown, f"policies select components that do not exist: {unknown}"


# ---------------------------------------------------------------------------
# Guard rails tied to the audit itself
# ---------------------------------------------------------------------------


def test_gateway_source_has_no_github_api_dependency() -> None:
    """Documents *why* the gateway needs no public egress.

    If someone later adds a direct GitHub call to the gateway, this test fails
    and forces a deliberate decision about egress instead of a silent one.
    """
    offenders = [
        path.name
        for path in GATEWAY_SRC.glob("*.ts")
        if not path.name.endswith(".test.ts")
        and re.search(r"api\.github\.com|github\.com", path.read_text(encoding="utf-8"))
    ]

    assert not offenders, (
        "gateway now talks to GitHub directly; revisit allow-gateway-egress: "
        f"{offenders}"
    )
