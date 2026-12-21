"""Offline contract for the manual/path-filtered Prometheus job. Never fetch release assets here."""

import re
from fnmatch import fnmatchcase
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ".github/workflows/monitoring.yml"


def config():
    return yaml.safe_load((ROOT / WORKFLOW).read_text(encoding="utf8"))


def test_monitoring_events_are_narrow_and_manual():
    events = config()["on"]
    assert set(events) == {"push", "pull_request", "workflow_dispatch"}
    assert events["push"]["branches"] == ["main"]
    filters = events["pull_request"]["paths"]
    assert filters == events["push"]["paths"]
    for path in (
        WORKFLOW,
        "monitoring/kps-values.yaml",
        "monitoring/obi-values.yaml",
        "triage/obi_rpc.py",
        "scripts/obi_rpc_review.py",
        "tests/test_obi_rpc.py",
        "tests/obi_rpc_loopback.py",
        "triage/holmes_io.py",
        "monitoring/business-probe/fixtures/alerts.yaml",
        "monitoring/business-probe/check_rules.py",
        "monitoring/business-probe/monitor.yaml",
        "monitoring/business-probe/amount-rules.yaml",
        "monitoring/product-probe/monitor.yaml",
        "monitoring/product-probe/sandbox.yaml",
        "monitoring/product-probe/cases.yaml",
        "monitoring/product-probe/check_rules.py",
        "scripts/product_probe.py",
        "triage/product_probe.py",
        "tests/test_product_monitor.py",
        "tests/test_product_page.py",
        "tests/test_product_probe.py",
        "scripts/business_probe.py",
        "triage/business_probe.py",
        "triage/amount_monitor.py",
        "experiments/business/amount_monitor.py",
    ):
        assert any(fnmatchcase(path, pattern) for pattern in filters)
    for path in (
        "README.md",
        "docs/NEXT.md",
        "results/sample.json",
        "scripts/holmes_batch.py",
        "triage/agents/base.py",
    ):
        assert not any(fnmatchcase(path, pattern) for pattern in filters)


def test_promtool_job_read_only_and_release_is_checked_before_extraction():
    cfg = config()
    assert cfg["permissions"] == {"contents": "read"}
    assert set(cfg["jobs"]) == {"promtool"}
    job = cfg["jobs"]["promtool"]
    assert "permissions" not in job and "environment" not in job
    assert 0 < job["timeout-minutes"] <= 10
    steps = job["steps"]
    actions = [s for s in steps if "uses" in s]
    assert all(re.fullmatch(r"actions/(checkout|setup-python)@[0-9a-f]{40}", s["uses"]) for s in actions)
    checkout = next(s for s in actions if s["uses"].startswith("actions/checkout@"))
    assert checkout["with"]["persist-credentials"] is False
    assert "secrets." not in str(cfg).lower()
    commands = "\n".join(s.get("run", "") for s in steps)
    assert not re.search(r"\b(kubectl|docker|helm|sudo|codex|holmes)\b", commands)
    step = next(s for s in steps if "PROM_SHA256" in s.get("env", {}))
    assert re.fullmatch(r"\d+\.\d+\.\d+", step["env"]["PROM_VERSION"])
    assert re.fullmatch(r"[0-9a-f]{64}", step["env"]["PROM_SHA256"])
    script = step["run"]
    assert "set -euo pipefail" in script and "linux-amd64" in script
    assert "https://github.com/prometheus/prometheus/releases/download/v" in script
    assert '"$PROM_SHA256" "$archive" | sha256sum --check --strict' in script
    assert (
        script.index("sha256sum") < script.index("tar --extract") < script.index("check_rules.py --promtool")
    )
    extraction = next(line for line in script.splitlines() if line.startswith("tar --extract"))
    assert '"$bundle/promtool"' in extraction and '"$bundle/prometheus"' in extraction
    loopback = 'python -B -I -S tests/obi_rpc_loopback.py --promtool "$work/promtool" --prometheus "$work/prometheus"'
    assert script.splitlines().count(loopback) == 1
    assert script.index(loopback) > script.index("tar --extract")
    for directory in ("business-probe", "product-probe"):
        cmd = f'python monitoring/{directory}/check_rules.py --promtool "$work/promtool"'
        assert script.splitlines().count(cmd) == 1
        assert script.index(cmd) > script.index("tar --extract")
