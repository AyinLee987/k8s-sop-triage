"""Render an independent, bounded three-container observation pod, without cluster access."""

from __future__ import annotations

import copy
import re
from pathlib import Path

import yaml

BASE = (
    Path(__file__).resolve().parents[2]
    / "boutique"
    / "kubernetes-manifests-v0.10.3.yaml"
)
NAME = "basket-check"
WORKER = Path(__file__).with_name("cart_probe_worker.py")


def render(namespace):
    if not re.fullmatch("sop-probes-[0-9a-f]{12}", namespace):
        raise ValueError("expected a disposable name")
    data = {
        m["metadata"]["name"]: m["spec"]["template"]["spec"]
        for m in yaml.safe_load_all(BASE.read_text(encoding="utf8"))
        if m and m["kind"] == "Deployment"
    }
    base = data["redis-cart"]
    redis = base["containers"][0]
    cart = data["cartservice"]["containers"][0]
    py = data["recommendationservice"]["containers"][0]
    if cart["env"] != [{"name": "REDIS_ADDR", "value": "redis-cart:6379"}]:
        raise ValueError("unexpected cart environment")
    cart["env"][0]["value"] = "127.0.0.1:16379"
    reader = {
        "name": "reader",
        "image": py["image"],
        "securityContext": copy.deepcopy(py["securityContext"]),
        "command": ["python", "-B", "-u", "-c", WORKER.read_text(encoding="utf8")],
        "resources": {
            "limits": {"cpu": "300m", "memory": "192Mi"},
            "requests": {"cpu": "50m", "memory": "32Mi"},
        },
    }
    images = "us-central1-docker.pkg.dev/google-samples/microservices-demo/"
    containers = [redis, reader, cart]
    for c, img in zip(
        containers,
        [
            "redis:alpine",
            images + "recommendationservice:v0.10.3",
            images + "cartservice:v0.10.3",
        ],
        strict=True,
    ):
        if c["image"] != img or c["securityContext"] != {
            "allowPrivilegeEscalation": False,
            "capabilities": {"drop": ["ALL"]},
            "privileged": False,
            "readOnlyRootFilesystem": True,
        }:
            raise ValueError("unexpected source image or security flags")
        c["imagePullPolicy"] = "Never"
    if base["volumes"] != [{"name": "redis-data", "emptyDir": {}}]:
        raise ValueError("expected an independent cache")
    labels = {"study": "cart-probe", "batch": namespace}
    spec = {
        "automountServiceAccountToken": False,
        "enableServiceLinks": False,
        "restartPolicy": "Never",
        "activeDeadlineSeconds": 550,
        "terminationGracePeriodSeconds": 5,
        "securityContext": {
            "fsGroup": 1000,
            "runAsUser": 1000,
            "runAsGroup": 1000,
            "runAsNonRoot": True,
            "seccompProfile": {"type": "RuntimeDefault"},
        },
        "volumes": base["volumes"],
        "containers": containers,
    }
    return (
        {
            "apiVersion": "v1",
            "kind": "Namespace",
            "metadata": {"name": namespace, "labels": labels},
        },
        {
            "apiVersion": "v1",
            "kind": "Pod",
            "metadata": {"namespace": namespace, "name": NAME, "labels": labels},
            "spec": spec,
        },
    )
