"""Compile optional lab manifests into isolated, native promtool checks. No cluster or network."""

from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

import yaml

ROOT = Path(__file__).resolve().parent
PROBE = "boutique-business-probe"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


def rules_and_contract():
    deploy, service = yaml.safe_load_all(read("sandbox.yaml"))
    monitor, probe = yaml.safe_load_all(read("monitor.yaml"))
    amount = yaml.safe_load(read("amount-rules.yaml"))
    for obj, kind in (
        (deploy, "Deployment"),
        (service, "Service"),
        (monitor, "ServiceMonitor"),
        (probe, "PrometheusRule"),
        (amount, "PrometheusRule"),
    ):
        require(obj["kind"] == kind and obj["metadata"]["namespace"] == "monitoring", f"bad {kind} scope")
    require(deploy["metadata"]["name"] == service["metadata"]["name"] == PROBE, "unexpected probe target")
    require(deploy["spec"]["replicas"] == 0, "probe must be disabled by default")
    pod = deploy["spec"]["template"]
    require(service["spec"]["selector"] == pod["metadata"]["labels"], "Service does not select the probe")
    require(
        monitor["spec"]["selector"]["matchLabels"] == service["metadata"]["labels"],
        "ServiceMonitor selector drift",
    )
    endpoint = monitor["spec"]["endpoints"][0]
    port = service["spec"]["ports"][0]
    require(endpoint["port"] == port["name"] and endpoint["path"] == "/metrics", "bad metrics endpoint")
    require(port["targetPort"] == pod["spec"]["containers"][0]["ports"][0]["name"], "bad Service targetPort")
    kps = yaml.safe_load(read("../kps-values.yaml"))
    spec = kps["prometheus"]["prometheusSpec"]
    require(
        spec["evaluationInterval"] == endpoint["interval"] == "15s", "fixture needs a 15s evaluation interval"
    )
    for option in ("ruleSelectorNilUsesHelmValues", "serviceMonitorSelectorNilUsesHelmValues"):
        require(spec[option] is False, f"{option} hides opt-in resources")
    require(
        kps.get("kubeStateMetrics", {}).get("enabled", True), "desired replica gate needs kube-state-metrics"
    )
    config = kps["alertmanager"]["config"]
    route = config["route"]
    require(
        route["receiver"] == "null" and {"name": "null"} in config["receivers"],
        "unexpected fallback receiver",
    )
    # This is an assertion on the checked-in chart values. Reject routing drift rather
    # than implementing a partial general-purpose Alertmanager router.
    routes = [r for r in route["routes"] if r["receiver"] != "null" or r.get("routes")]
    require(
        routes
        == [
            {"receiver": "holmes-triage", "matchers": ['alertname =~ "Boutique.+"', 'namespace = "boutique"']}
        ],
        "review all non-null Alertmanager routes before using this lab",
    )
    groups = probe["spec"]["groups"] + amount["spec"]["groups"]
    rules = [rule for group in groups for rule in group["rules"]]
    require(len({r["alert"] for r in rules}) == len(rules) == 11, "unexpected alert inventory")
    for r in rules:
        require(
            r["alert"].startswith("Synthetic") and "Boutique" not in r["alert"], "potential webhook match"
        )
        require(
            r["labels"] == {"severity": "warning"} and r["annotations"].get("summary"),
            "unexpected alert labels",
        )
    return groups


def make_tests(groups):
    rules = {r["alert"]: r for g in groups for r in g["rules"]}
    tests, positive = [], set()
    scenarios = yaml.safe_load(read("fixtures/alerts.yaml"))
    for case in scenarios:
        checks = []
        for when, expected in case["expect"].items():
            require(expected.keys() <= rules.keys(), "unknown expected alert")
            for name, rule in rules.items():
                matches = []
                for labels in expected.get(name, []):
                    positive.add(name)
                    matches.append(
                        {
                            "exp_labels": {**labels, "severity": "warning"},
                            "exp_annotations": rule["annotations"],
                        }
                    )
                checks.append({"eval_time": when, "alertname": name, "exp_alerts": matches})
        inputs = [{"series": name, "values": values} for name, values in case["series"].items()]
        tests.append(
            {"name": case["name"], "interval": "15s", "input_series": inputs, "alert_rule_test": checks}
        )
    require(positive == set(rules), "every rule needs a firing example")
    return {"rule_files": ["rules.yaml"], "evaluation_interval": "15s", "tests": tests}


def metric_samples():
    """Use real renderers and synthetic observations, never HTTP or cluster traffic."""
    sys.path.insert(0, str(ROOT.parents[1]))
    try:
        from triage.amount_monitor import Reconciler, render
        from triage.business_probe import CHECKS, ProbeMetrics, ProbeResult
    finally:
        sys.path.pop(0)
    probe = ProbeMetrics()
    yield probe.render()
    checks = dict.fromkeys(CHECKS, "pass")
    checks["cart_cleared"] = "fail"
    probe.record(ProbeResult("violation", "done", checks, "", 200, 0.15))
    yield probe.render()
    checks = dict.fromkeys(CHECKS, "unknown")
    checks["cart_contents"] = "pass"
    probe.record(ProbeResult("failed", "checkout", checks, "unexpected_http", 500, 0.18))
    yield probe.render()

    monitor = Reconciler()
    yield render(monitor.summary()).encode("ascii")
    monitor.observe(
        "demo",
        {
            "order": 1,
            "quantity": 2,
            "unit": 517,
            "shipping": 200,
            "order_unit": 517,
            "order_shipping": 200,
            "cart": 1234,
            "receipt": 1234,
            "charge": 717,
        },
    )
    yield render(monitor.summary()).encode("ascii")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--promtool", default="promtool", help="path to a local promtool binary")
    args = parser.parse_args()
    binary = shutil.which(args.promtool)
    if binary is None:
        parser.error("provide --promtool PATH or put promtool on PATH")
    executable = Path(binary).resolve()
    groups = rules_and_contract()
    data = make_tests(groups)
    with TemporaryDirectory(prefix="synthetic-alerts-") as temp:
        for name, doc in (("rules", {"groups": groups}), ("cases", data)):
            (Path(temp) / f"{name}.yaml").write_text(
                yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8"
            )
        subprocess.run([executable, "check", "rules", "rules.yaml"], cwd=temp, check=True, timeout=30)
        subprocess.run([executable, "test", "rules", "cases.yaml"], cwd=temp, check=True, timeout=30)
        samples = list(metric_samples())
        for sample in samples:
            subprocess.run([executable, "check", "metrics"], cwd=temp, input=sample, check=True, timeout=30)
    print(f"{len(samples)} renderer snapshots passed promtool check metrics.")
    total = sum(len(t["alert_rule_test"]) for t in data["tests"])
    print(f"{len(data['tests'])} scenarios, {total} alert assertions, chart contract passed.")


if __name__ == "__main__":
    main()
