"""Render a bounded catalog and loopback reader pair, without a cluster client."""

import re
from pathlib import Path

from experiments.business import recommendation_probe_pod as base

NAME = "catalog-boundary"
WORKER = Path(__file__).with_name("catalog_boundary_worker.py")
IMAGE = (
    "us-central1-docker.pkg.dev/google-samples/microservices-demo/"
    "productcatalogservice:v0.10.3"
)
_INTERNAL_MS = {
    "baseline": 0,
    "internal": 205,
    "relay": 0,
    "split": 102,
    "detail": 0,
    "second": 0,
}


def _catalog(security, delay):
    import yaml

    deployments = [
        obj["spec"]["template"]["spec"]["containers"]
        for obj in yaml.safe_load_all(base.BASE.read_text(encoding="utf8"))
        if obj
        and obj["kind"] == "Deployment"
        and obj["metadata"]["name"] == "productcatalogservice"
    ]
    if len(deployments) != 1 or len(deployments[0]) != 1:
        raise ValueError("expected a single catalog server")
    source = deployments[0][0]
    if (
        source["name"] != "server"
        or source["image"] != IMAGE
        or source["securityContext"] != security
    ):
        raise ValueError("unexpected catalog image or security flags")
    env = [
        {"name": "PORT", "value": "3550"},
        {"name": "DISABLE_PROFILER", "value": "1"},
        {"name": "ENABLE_TRACING", "value": "1"},
        {"name": "COLLECTOR_SERVICE_ADDR", "value": "127.0.0.1:14317"},
    ]
    if delay:
        env.append({"name": "EXTRA_LATENCY", "value": f"{delay}ms"})
    return {
        "name": source["name"],
        "image": source["image"],
        "imagePullPolicy": "Never",
        "securityContext": source["securityContext"],
        "resources": source["resources"],
        "ports": [{"containerPort": 3550}],
        "env": env,
    }


def render(namespace, mode):
    if type(namespace) is not str or not re.fullmatch(
        "sop-catalog-[0-9a-f]{12}", namespace
    ):
        raise ValueError("expected a disposable catalog namespace")
    if type(mode) is not str or mode not in _INTERNAL_MS:
        raise ValueError("unexpected catalog mode")
    recommendation = base._server()
    security = recommendation["securityContext"]
    server = _catalog(security, _INTERNAL_MS[mode])
    reader = {
        "name": "reader",
        "image": recommendation["image"],
        "imagePullPolicy": "Never",
        "securityContext": security,
        "command": [
            "python",
            "-B",
            "-u",
            "-c",
            WORKER.read_text(encoding="utf8"),
            mode,
        ],
        "resources": {
            "limits": {"cpu": "500m", "memory": "256Mi"},
            "requests": {"cpu": "50m", "memory": "32Mi"},
        },
    }
    labels = {"study": NAME, "batch": namespace}
    return (
        {
            "apiVersion": "v1",
            "kind": "Namespace",
            "metadata": {"name": namespace, "labels": labels},
        },
        {
            "apiVersion": "v1",
            "kind": "Pod",
            "metadata": {"namespace": namespace, "name": NAME, "labels": labels.copy()},
            "spec": {
                "automountServiceAccountToken": False,
                "enableServiceLinks": False,
                "restartPolicy": "Never",
                "activeDeadlineSeconds": 180,
                "terminationGracePeriodSeconds": 5,
                "securityContext": {
                    "fsGroup": 1000,
                    "runAsUser": 1000,
                    "runAsGroup": 1000,
                    "runAsNonRoot": True,
                    "seccompProfile": {"type": "RuntimeDefault"},
                },
                "containers": [server, reader],
            },
        },
    )
