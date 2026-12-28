"""Render two-container restart controls without a cluster client."""

from __future__ import annotations

import re
from copy import deepcopy

from .recommendation_probe_pod import _server


def _container(source, name, exit_once):
    # Each container's emptyDir survives its own restart for this Pod's lifetime.
    program = f"""import time
try:
    open("/state/started", "x").close()
except FileExistsError:
    pass
else:
    if {exit_once}:
        print("EXIT {name}")
        raise SystemExit(17)
print("RUN {name}")
time.sleep(200)
"""
    return {
        "name": name,
        "image": source["image"],
        "imagePullPolicy": "Never",
        "securityContext": deepcopy(source["securityContext"]),
        "command": ["python", "-I", "-S", "-B", "-u", "-c", program],
        "volumeMounts": [{"name": name, "mountPath": "/state"}],
        "resources": {
            "requests": {"cpu": "10m", "memory": "16Mi"},
            "limits": {"cpu": "150m", "memory": "64Mi"},
        },
    }


def render(namespace, aux):
    if type(namespace) is not str or not re.fullmatch(
        r"sop-restart-[0-9a-f]{12}", namespace
    ):
        raise ValueError("expected a disposable restart namespace")
    if type(aux) is not str or aux not in ("log-shipper", "telemetry"):
        raise ValueError("unexpected auxiliary container")

    source = _server()
    names = ("server", aux)
    modes = [(), ("server",), (aux,), names]
    if aux == "telemetry":
        modes.reverse()
    ns = {
        "apiVersion": "v1",
        "kind": "Namespace",
        "metadata": {"name": namespace, "labels": {"batch": namespace}},
    }
    pods = []
    for number, exits in enumerate(modes, 1):
        spec = {
            "automountServiceAccountToken": False,
            "enableServiceLinks": False,
            "dnsPolicy": "None",
            "dnsConfig": {"nameservers": ["127.0.0.1"]},
            "restartPolicy": "OnFailure",
            "activeDeadlineSeconds": 180,
            "terminationGracePeriodSeconds": 2,
            "securityContext": {
                "fsGroup": 1000,
                "runAsUser": 1000,
                "runAsGroup": 1000,
                "runAsNonRoot": True,
                "seccompProfile": {"type": "RuntimeDefault"},
            },
            "volumes": [
                {"name": name, "emptyDir": {"medium": "Memory", "sizeLimit": "64Ki"}}
                for name in names
            ],
            "containers": [_container(source, name, name in exits) for name in names],
        }
        pods.append(
            {
                "apiVersion": "v1",
                "kind": "Pod",
                "metadata": {
                    "name": f"sample-{number}",
                    "namespace": namespace,
                    "labels": {"batch": namespace},
                },
                "spec": spec,
            }
        )
    return ns, pods
