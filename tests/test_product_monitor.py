"""Product-page sandbox contract and offline promtool wiring."""

import runpy
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
LAB = ROOT / "monitoring" / "product-probe"


@pytest.fixture
def checker():
    return runpy.run_path(str(LAB / "check_rules.py"))["main"].__globals__


def test_projected_files_can_start_the_configured_cli(checker, tmp_path):
    checker["rules_and_contract"]()
    deploy, _ = yaml.safe_load_all(checker["read"]("sandbox.yaml"))
    pod = deploy["spec"]["template"]["spec"]
    container = pod["containers"][0]
    for item in pod["volumes"][0]["configMap"]["items"]:
        target = tmp_path / item["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((ROOT / item["path"]).read_bytes())
    # Use only the projected files and stdlib. Stop at server dispatch, before
    # opening a listener or making any request (also block sockets defensively).
    script = """
import runpy, sys
def offline(event, args):
    if event.startswith("socket."):
        raise RuntimeError("unexpected network access")
sys.addaudithook(offline)
main = runpy.run_path("scripts/product_probe.py")["main"]
def serve(address, interval, metrics, attempt):
    assert address == ("0.0.0.0", 9191) and interval == 60
    assert metrics.expected == 4 and callable(attempt)
    return 17
main.__globals__["serve_metrics"] = serve
assert main(sys.argv[1:]) == 17
"""
    subprocess.run(
        [sys.executable, "-IBS", "-c", script, *container["args"]],
        cwd=tmp_path,
        check=True,
        timeout=10,
    )


POD = (0, "spec", "template", "spec")
CONTAINER = (*POD, "containers", 0)
RULES = (1, "spec", "groups", 0, "rules")
CHART = (0, "prometheus", "prometheusSpec")


@pytest.mark.parametrize(
    ("file", "path", "invalid"),
    [
        ("sandbox", (0, "spec", "replicas"), 1),
        ("sandbox", (0, "spec", "replicas"), False),
        ("sandbox", (*POD, "automountServiceAccountToken"), True),
        ("sandbox", (*POD, "hostNetwork"), True),
        (
            "sandbox",
            (*POD, "volumes", 0, "configMap", "items", 1, "path"),
            "triage/other.py",
        ),
        ("sandbox", (*CONTAINER, "volumeMounts", 0, "readOnly"), False),
        ("sandbox", (*CONTAINER, "image"), "python:latest"),
        ("sandbox", (*CONTAINER, "command", 2), "/probe/scripts/business_probe.py"),
        ("sandbox", (*CONTAINER, "args", 0), "--serve"),
        ("sandbox", (*CONTAINER, "args", 2), "http://other.invalid"),
        ("sandbox", (*CONTAINER, "args", 4), "0"),
        ("sandbox", (1, "spec", "type"), "NodePort"),
        ("sandbox", (1, "spec", "ports", 0, "targetPort"), "http"),
        ("sandbox", (1, "spec", "selector", "app"), "frontend"),
        ("monitor", (0, "spec", "namespaceSelector"), {"any": True}),
        ("monitor", (0, "spec", "selector"), {}),
        ("monitor", (0, "spec", "endpoints", 0, "path"), "/"),
        ("monitor", (*RULES, 0, "expr"), 'up{namespace="monitoring",service="other"}'),
        ("monitor", (*RULES, 3, "alert"), "BoutiqueProduct"),
        ("monitor", (*RULES, 3, "labels", "namespace"), "boutique"),
        ("../kps-values", (*CHART, "ruleSelectorNilUsesHelmValues"), True),
        (
            "../kps-values",
            (*CHART, "serviceMonitorSelector"),
            {"matchLabels": {"release": "kps"}},
        ),
        ("../kps-values", (0, "kubeStateMetrics"), {"enabled": False}),
        (
            "../kps-values",
            (0, "alertmanager", "config", "route", "receiver"),
            "holmes-triage",
        ),
        (
            "../kps-values",
            (0, "alertmanager", "config", "route", "routes", 1, "matchers"),
            [],
        ),
    ],
)
def test_reject_drift(checker, monkeypatch, file, path, invalid):
    read = checker["read"]
    name = file + ".yaml"
    docs = list(yaml.safe_load_all(read(name)))
    node = docs
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = invalid
    monkeypatch.setitem(
        checker, "read", lambda f: yaml.safe_dump_all(docs) if f == name else read(f)
    )
    with pytest.raises(ValueError):
        checker["rules_and_contract"]()


def test_native_cases_reject_wrong_files_and_missing_alerts(checker):
    text = checker["read"]("cases.yaml")
    for old, new in (
        ("rules.yaml", "missing.yaml"),
        ("SyntheticProductProbeFailed", "SyntheticProductProbeMissing"),
    ):
        with pytest.raises(ValueError):
            checker["native_cases"](text.replace(old, new))


def test_cli_preserves_native_cases_and_validates_renderer(checker, monkeypatch):
    groups = checker["rules_and_contract"]()
    raw = checker["read"]("cases.yaml")
    tests = checker["native_cases"](raw)
    assert any(s["values"] == "0x24" for t in tests for s in t["input_series"])
    calls, snapshots = [], []

    def run(cmd, *, cwd, check, timeout, input=None):
        assert cmd[0] == Path(sys.executable).resolve() and check and timeout > 0
        calls.append(cmd[1:])
        assert Path(cwd) != LAB
        assert yaml.safe_load(
            (Path(cwd) / "rules.yaml").read_text(encoding="utf-8")
        ) == {"groups": groups}
        assert (Path(cwd) / "cases.yaml").read_text(encoding="utf-8") == raw
        if input is not None:
            lines = input.decode("ascii").splitlines()
            snapshots.append(
                dict(line.split() for line in lines if not line.startswith("#"))
            )

    monkeypatch.setattr(subprocess, "run", run)
    checker["main"](["--promtool", sys.executable])
    assert (
        calls
        == [["check", "rules", "rules.yaml"], ["test", "rules", "cases.yaml"]]
        + [["check", "metrics"]] * 8
    )
    counts = Counter()
    prefix = "boutique_product_probe_"
    statuses = [None, "ok", "violation", "violation", "unknown", "failed", "ok", "ok"]
    cards = [None, 4, 0, 4, None, None, 4, 0]
    for i, (sample, status, visible) in enumerate(
        zip(snapshots, statuses, cards, strict=True)
    ):
        if i == 7:
            counts.clear()  # Independent healthy control with zero expected cards.
        finished = int(sample.pop(prefix + "last_finished_seconds"))
        assert finished == 0 if status is None else finished > 0
        expected = {prefix + "expected_cards": "0" if i == 7 else "4"}
        if visible is not None:
            expected[prefix + "last_visible_cards"] = str(visible)
        if status:
            counts[status] += 1
        for s in ("ok", "violation", "unknown", "failed"):
            expected[prefix + f'runs_total{{status="{s}"}}'] = str(counts[s])
            if status:
                expected[prefix + f'last_status{{status="{s}"}}'] = str(
                    int(s == status)
                )
        assert sample == expected
