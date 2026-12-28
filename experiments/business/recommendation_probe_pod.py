"""Render a disposable recommendation trace probe. No cluster client or execution."""

from __future__ import annotations

import copy
import re
from pathlib import Path

BASE = (
    Path(__file__).resolve().parents[2]
    / "boutique"
    / "kubernetes-manifests-v0.10.3.yaml"
)
NAME = "recommendation-check"
WORKER = Path(__file__).with_name("recommendation_probe_worker.py")
IMAGE = (
    "us-central1-docker.pkg.dev/google-samples/microservices-demo/"
    "recommendationservice:v0.10.3"
)


def _server():
    # Reading the archived spans does not require the manifest renderer.
    import yaml

    deployments = [
        obj["spec"]["template"]["spec"]["containers"]
        for obj in yaml.safe_load_all(BASE.read_text(encoding="utf8"))
        if obj
        and obj["kind"] == "Deployment"
        and obj["metadata"]["name"] == "recommendationservice"
    ]
    if len(deployments) != 1 or len(deployments[0]) != 1:
        raise ValueError("expected a single recommendation server")
    source = deployments[0][0]
    if (
        source["name"] != "server"
        or source["image"] != IMAGE
        or source["securityContext"]
        != {
            "allowPrivilegeEscalation": False,
            "capabilities": {"drop": ["ALL"]},
            "privileged": False,
            "readOnlyRootFilesystem": True,
        }
    ):
        raise ValueError("unexpected recommendation image or security flags")

    # Keep the image entry point. No kubelet probes should enter the trace sample.
    return {
        "name": source["name"],
        "image": source["image"],
        "imagePullPolicy": "Never",
        "securityContext": source["securityContext"],
        "resources": source["resources"],
        "ports": [{"containerPort": 8080}],
        "env": [
            {"name": "PORT", "value": "8080"},
            {"name": "DISABLE_PROFILER", "value": "1"},
            {"name": "PRODUCT_CATALOG_SERVICE_ADDR", "value": "127.0.0.1:13550"},
            {"name": "ENABLE_TRACING", "value": "1"},
            {"name": "COLLECTOR_SERVICE_ADDR", "value": "127.0.0.1:14317"},
        ],
    }


def render(namespace):
    if not isinstance(namespace, str) or not re.fullmatch(
        "sop-trace-[0-9a-f]{12}", namespace
    ):
        raise ValueError("expected a disposable trace namespace")
    server = _server()
    reader = {
        "name": "reader",
        "image": server["image"],
        "imagePullPolicy": "Never",
        "securityContext": copy.deepcopy(server["securityContext"]),
        "command": ["python", "-B", "-u", "-c", WORKER.read_text(encoding="utf8")],
        "resources": {
            "limits": {"cpu": "500m", "memory": "256Mi"},
            "requests": {"cpu": "50m", "memory": "32Mi"},
        },
    }
    labels = {"study": "recommendation-probe", "batch": namespace}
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
                "activeDeadlineSeconds": 200,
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
