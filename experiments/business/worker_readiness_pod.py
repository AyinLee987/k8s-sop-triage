"""Bounded disposable readiness control, without collector or liveness restarts."""

from __future__ import annotations

from pathlib import Path

import yaml

from experiments.business import recommendation_probe_pod as base

NAME = "worker-check"
WORKER = Path(__file__).with_name("worker_readiness.py")


def render(namespace, order):
    if order not in ("9,10", "10,9"):
        raise ValueError("unexpected order")
    ns, pod = base.render(namespace)
    for obj in [ns, pod]:
        obj["metadata"]["labels"]["study"] = "worker-check"
    pod["metadata"]["name"] = NAME
    server, reader = pod["spec"]["containers"]
    server["env"] = [
        item
        for item in server["env"]
        if item["name"] not in ("ENABLE_TRACING", "COLLECTOR_SERVICE_ADDR")
    ]
    source = next(
        m
        for m in yaml.safe_load_all(base.BASE.read_text(encoding="utf8"))
        if m
        and m["kind"] == "Deployment"
        and m["metadata"]["name"] == "recommendationservice"
    )
    probe = source["spec"]["template"]["spec"]["containers"][0]["readinessProbe"]
    if probe != {"periodSeconds": 5, "grpc": {"port": 8080}}:
        raise ValueError("unexpected readiness")
    server["readinessProbe"] = probe
    reader["command"] = [
        "python",
        "-B",
        "-u",
        "-c",
        WORKER.read_text(encoding="utf8"),
        order,
    ]
    return ns, pod
