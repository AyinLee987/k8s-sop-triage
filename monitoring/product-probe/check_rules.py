"""Validate the opt-in product probe and run native promtool checks entirely offline."""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

ROOT = Path(__file__).resolve().parent
PROBE = "boutique-product-probe"
LABELS = {"app": PROBE}
CODE = {
    "cli.py": "scripts/product_probe.py",
    "probe.py": "triage/product_probe.py",
    "business_probe.py": "triage/business_probe.py",
}
ALERTS = {
    "SyntheticProductRecommendationViolation",
    "SyntheticProductProbeFailed",
    "SyntheticProductProbeUnknown",
    "SyntheticProductProbeMissing",
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


def _sandbox(deploy, service, monitor):
    spec = deploy["spec"]
    require(
        type(spec["replicas"]) is int and spec["replicas"] == 0,
        "probe must be disabled by default",
    )
    require(spec["strategy"] == {"type": "Recreate"}, "unexpected rollout strategy")
    pod = spec["template"]["spec"]
    require(spec["selector"] == {"matchLabels": LABELS}, "bad deployment selector")
    require(spec["template"]["metadata"]["labels"] == LABELS, "unexpected pod labels")
    require(
        set(pod)
        == {"automountServiceAccountToken", "securityContext", "containers", "volumes"}
        and pod["automountServiceAccountToken"] is False,
        "unsafe pod settings",
    )
    require(
        pod["securityContext"]
        == {
            "runAsUser": 65532,
            "runAsGroup": 65532,
            "runAsNonRoot": True,
            "seccompProfile": {"type": "RuntimeDefault"},
        },
        "unexpected pod security context",
    )
    (container,) = pod["containers"]
    require(
        set(container)
        == {
            "name",
            "image",
            "command",
            "args",
            "ports",
            "readinessProbe",
            "securityContext",
            "resources",
            "volumeMounts",
        },
        "unexpected container settings",
    )
    require(
        container["name"] == "probe" and container["image"] == "python:3.13-slim",
        "unexpected probe image",
    )
    require(
        container["command"] == ["python", "-IB", "/probe/scripts/product_probe.py"],
        "wrong probe command",
    )
    require(
        container["args"]
        == [
            "--sandbox",
            "--base-url",
            "http://frontend.boutique.svc.cluster.local",
            "--expected-cards",
            "4",
            "--serve",
            "--listen",
            "0.0.0.0",
            "--port",
            "9191",
            "--interval",
            "60",
        ],
        "unexpected product probe arguments",
    )
    require(
        container["securityContext"]
        == {
            "allowPrivilegeEscalation": False,
            "readOnlyRootFilesystem": True,
            "capabilities": {"drop": ["ALL"]},
        },
        "unexpected container security context",
    )
    require(
        container["volumeMounts"]
        == [{"name": "code", "mountPath": "/probe", "readOnly": True}],
        "expected read-only code mount",
    )
    (volume,) = pod["volumes"]
    require(
        volume["name"] == "code"
        and set(volume) == {"name", "configMap"}
        and volume["configMap"]
        == {"name": PROBE, "items": [{"key": k, "path": v} for k, v in CODE.items()]},
        "wrong ConfigMap projection",
    )
    require(
        container["ports"] == [{"name": "metrics", "containerPort": 9191}]
        and container["readinessProbe"]
        == {"httpGet": {"path": "/metrics", "port": "metrics"}},
        "wrong probe port or readiness check",
    )
    require(
        service["metadata"]["labels"] == LABELS
        and service["spec"]
        == {
            "selector": LABELS,
            "ports": [{"name": "metrics", "port": 9191, "targetPort": "metrics"}],
        },
        "unexpected Service target or exposure",
    )
    require(
        monitor["spec"]
        == {
            "selector": {"matchLabels": LABELS},
            "endpoints": [
                {
                    "port": "metrics",
                    "path": "/metrics",
                    "interval": "15s",
                    "scrapeTimeout": "5s",
                }
            ],
        },
        "unexpected ServiceMonitor selector or endpoint",
    )


def _chart(kps):
    spec = kps["prometheus"]["prometheusSpec"]
    require(
        spec["evaluationInterval"] == spec["scrapeInterval"] == "15s",
        "unexpected chart intervals",
    )
    for key in ("rule", "serviceMonitor"):
        require(
            spec[key + "SelectorNilUsesHelmValues"] is False
            and not spec.get(key + "Selector")
            and not spec.get(key + "NamespaceSelector"),
            f"review {key} selection",
        )
    require(
        kps.get("kubeStateMetrics", {}).get("enabled", True) is True,
        "replica gate needs kube-state-metrics",
    )
    config = kps["alertmanager"]["config"]
    route = config["route"]
    require(
        route["receiver"] == "null"
        and [r for r in config["receivers"] if r["name"] == "null"]
        == [{"name": "null"}],
        "unexpected fallback receiver",
    )
    active = [r for r in route["routes"] if r["receiver"] != "null" or r.get("routes")]
    require(
        active
        == [
            {
                "receiver": "holmes-triage",
                "matchers": ['alertname =~ "Boutique.+"', 'namespace = "boutique"'],
            }
        ],
        "review non-null Alertmanager routes",
    )


def rules_and_contract():
    deploy, service = yaml.safe_load_all(read("sandbox.yaml"))
    monitor, rule = yaml.safe_load_all(read("monitor.yaml"))
    for obj, kind, api in (
        (deploy, "Deployment", "apps/v1"),
        (service, "Service", "v1"),
        (monitor, "ServiceMonitor", "monitoring.coreos.com/v1"),
        (rule, "PrometheusRule", "monitoring.coreos.com/v1"),
    ):
        require(
            obj["kind"] == kind
            and obj["apiVersion"] == api
            and obj["metadata"]["namespace"] == "monitoring"
            and obj["metadata"]["name"] == PROBE,
            f"bad {kind} target",
        )
    _sandbox(deploy, service, monitor)
    _chart(yaml.safe_load(read("../kps-values.yaml")))
    groups = rule["spec"]["groups"]
    (group,) = groups
    require(
        set(group) == {"name", "interval", "rules"}
        and group["name"] == "synthetic-product-page"
        and group["interval"] == "15s",
        "unexpected evaluation group",
    )
    records, alerts = group["rules"][:3], group["rules"][3:]
    require(
        all(set(r) == {"record", "expr"} for r in records)
        and [r.get("record") for r in records]
        == [f"synthetic_product_probe:{k}" for k in ("fresh", "state", "confirmed")],
        "unexpected recording rule order",
    )
    require(
        len(alerts) == len(ALERTS) and {r.get("alert") for r in alerts} == ALERTS,
        "unexpected alert inventory",
    )
    for alert in alerts:
        require(
            alert["labels"] == {"severity": "warning"}
            and alert["annotations"].get("summary"),
            "bad alert labels",
        )
    # Pin the selectors used by the checked-in expressions. Evaluation itself
    # belongs to promtool rather than a second PromQL implementation.
    sources = set()
    for r in group["rules"]:
        for token in re.finditer(
            r"\b(boutique_product_probe_\w+|up|kube_deployment_spec_replicas)\b",
            r["expr"],
        ):
            sources.add(token[0])
            label = (
                "deployment"
                if token[0] == "kube_deployment_spec_replicas"
                else "service"
            )
            prefix = f'{{namespace="monitoring",{label}="{PROBE}"'
            require(
                r["expr"].startswith(prefix, token.end()), "unexpected metric selector"
            )
    require(
        sources
        == {
            "up",
            "kube_deployment_spec_replicas",
            "boutique_product_probe_last_finished_seconds",
            "boutique_product_probe_last_status",
            "boutique_product_probe_last_visible_cards",
            "boutique_product_probe_expected_cards",
        },
        "unexpected rule inputs",
    )
    return groups


def native_cases(text):
    # Keep the original file for promtool. A YAML 1.1 round trip turns
    # Prometheus repetition strings such as 0x24 into hexadecimal integers.
    data = yaml.load(text, Loader=yaml.BaseLoader)
    require(
        data["rule_files"] == ["rules.yaml"] and data["evaluation_interval"] == "15s",
        "unexpected case inputs",
    )
    tests = data["tests"]
    require(len({t["name"] for t in tests}) == len(tests), "duplicate case name")
    firing, silent = set(), set()
    for case in tests:
        require(
            case["interval"] == "15s"
            and (case.get("alert_rule_test") or case.get("promql_expr_test")),
            "missing case assertions or wrong interval",
        )
        for check in case.get("alert_rule_test", []):
            (firing if check["exp_alerts"] else silent).add(check["alertname"])
    require(
        firing == silent == ALERTS, "each alert needs both firing and silent examples"
    )
    return tests


def metric_samples():
    sys.path.insert(0, str(ROOT.parents[1]))
    try:
        from triage.product_probe import ProductMetrics, ProductResult
    finally:
        sys.path.pop(0)
    probe = ProductMetrics(4)
    yield probe.render()
    for status, reason, cards, code in (
        ("ok", "", 4, 200),
        ("violation", "count_mismatch", 0, 200),
        ("violation", "duplicate_product", 4, 200),
        ("unknown", "unrecognized_page", None, 200),
        ("failed", "unexpected_http", None, 500),
        ("ok", "", 4, 200),
    ):
        probe.record(ProductResult(status, reason, 4, cards, code, 0.1))
        yield probe.render()
    control = ProductMetrics(0)
    control.record(ProductResult("ok", "", 0, 0, 200, 0.1))
    yield control.render()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--promtool", default="promtool", help="path to a local promtool binary"
    )
    binary = shutil.which(parser.parse_args(argv).promtool)
    if binary is None:
        parser.error("provide --promtool PATH or put promtool on PATH")
    executable = Path(binary).resolve()
    groups = rules_and_contract()
    raw = read("cases.yaml")
    tests = native_cases(raw)
    with TemporaryDirectory(prefix="product-alerts-") as temp:
        (Path(temp) / "rules.yaml").write_text(
            yaml.safe_dump({"groups": groups}, allow_unicode=True), encoding="utf-8"
        )
        (Path(temp) / "cases.yaml").write_text(raw, encoding="utf-8")
        subprocess.run(
            [executable, "check", "rules", "rules.yaml"],
            cwd=temp,
            check=True,
            timeout=30,
        )
        subprocess.run(
            [executable, "test", "rules", "cases.yaml"],
            cwd=temp,
            check=True,
            timeout=30,
        )
        samples = list(metric_samples())
        for sample in samples:
            subprocess.run(
                [executable, "check", "metrics"],
                cwd=temp,
                input=sample,
                check=True,
                timeout=30,
            )
    print(f"{len(samples)} renderer snapshots passed promtool check metrics.")
    total = sum(
        len(t.get(k, []))
        for t in tests
        for k in ("alert_rule_test", "promql_expr_test")
    )
    print(f"{len(tests)} scenarios, {total} assertions, chart contract passed.")


if __name__ == "__main__":
    main()
