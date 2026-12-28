"""Render a small two-container accounting check. No cluster operations."""

import re
from pathlib import Path

from experiments.business.recommendation_probe_pod import IMAGE

CASES = {
    "quiet": (False, False),
    "app-only": (True, False),
    "aux-only": (False, True),
    "dual": (True, True),
}
NAMES = ("server", "shipper")
WORKER = Path(__file__).with_name("cfs_local_worker.py")
PROJECT = "cfs-window-check"


def manifests(namespace, *, wake_light=False):
    if not re.fullmatch(r"cfs-probe-[a-f0-9]{12}", namespace):
        raise ValueError("unexpected temporary namespace")
    labels = {"app.kubernetes.io/name": PROJECT, "experiment": namespace}
    ns = {
        "apiVersion": "v1",
        "kind": "Namespace",
        "metadata": {
            "name": namespace,
            "labels": {**labels, "pod-security.kubernetes.io/enforce": "restricted"},
        },
    }
    pods = []
    code = WORKER.read_text(encoding="utf8")
    for name, flags in CASES.items():
        containers = []
        for ident, busy in zip(NAMES, flags, strict=True):
            containers.append(
                {
                    "name": ident,
                    "image": IMAGE,
                    "imagePullPolicy": "Never",
                    "command": [
                        "python",
                        "-I",
                        "-S",
                        "-B",
                        "-u",
                        "-c",
                        code,
                        "active" if busy else ("light" if wake_light else "rest"),
                    ],
                    "resources": {
                        "requests": {"cpu": "50m", "memory": "64Mi"},
                        "limits": {"cpu": "50m", "memory": "64Mi"},
                    },
                    "securityContext": {
                        "allowPrivilegeEscalation": False,
                        "readOnlyRootFilesystem": True,
                        "capabilities": {"drop": ["ALL"]},
                    },
                }
            )
        pods.append(
            {
                "apiVersion": "v1",
                "kind": "Pod",
                "metadata": {
                    "name": name,
                    "namespace": namespace,
                    "labels": dict(labels),
                },
                "spec": {
                    "restartPolicy": "Never",
                    "activeDeadlineSeconds": 180,
                    "terminationGracePeriodSeconds": 2,
                    "automountServiceAccountToken": False,
                    "enableServiceLinks": False,
                    "securityContext": {
                        "runAsNonRoot": True,
                        "runAsUser": 1000,
                        "runAsGroup": 1000,
                        "seccompProfile": {"type": "RuntimeDefault"},
                    },
                    "containers": containers,
                },
            }
        )
    return ns, pods
