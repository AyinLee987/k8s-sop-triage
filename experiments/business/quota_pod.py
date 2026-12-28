"""Render a three-period CPU crossover and guarded JSON patches. No cluster client."""

import random
import re
from copy import deepcopy
from pathlib import Path

from experiments.business.recommendation_probe_pod import _server

PROJECT = "quota-cross"
NAMES = ("server", "shipper", "reader")
PODS = ("east", "south", "west")
ARMS = ("base", "service", "side")
WORKER = Path(__file__).with_name("quota_worker.py")


def plan():
    """Shuffle the arm labels and period order of a cyclic Latin square."""
    rng = random.Random(2026123115)
    labels = rng.sample(ARMS, 3)
    return [
        {pod: labels[(i + offset) % 3] for i, pod in enumerate(PODS)}
        for offset in rng.sample(range(3), 3)
    ]


def limits(arm):
    if arm not in ARMS:
        raise ValueError("unknown CPU arm")
    return {
        "server": 250 if arm == "service" else 25,
        "shipper": 250 if arm == "side" else 25,
        "reader": 1000,
    }


def _cpu(millis):
    # JSON Patch 'test' compares the API's canonical Quantity strings.
    return "1" if millis == 1000 else f"{millis}m"


def _containers():
    server = _server()
    server["env"] = [
        v
        for v in server["env"]
        if v["name"] not in ("ENABLE_TRACING", "COLLECTOR_SERVICE_ADDR")
    ] + [{"name": "ENABLE_TRACING", "value": "0"}]
    server["resources"]["requests"]["cpu"] = "20m"
    code = WORKER.read_text(encoding="utf8")
    containers = [server]
    for name, cpu, memory, cap in (
        ("shipper", "20m", "16Mi", "64Mi"),
        ("reader", "100m", "64Mi", "256Mi"),
    ):
        containers.append(
            {
                "name": name,
                "image": server["image"],
                "imagePullPolicy": "Never",
                "securityContext": deepcopy(server["securityContext"]),
                "command": ["python", "-B", "-u", "-c", code, name],
                "resources": {
                    "requests": {"cpu": cpu, "memory": memory},
                    "limits": {"memory": cap},
                },
            }
        )
    return containers


def manifests(namespace):
    if not isinstance(namespace, str) or not re.fullmatch(
        r"quota-cross-[a-f0-9]{12}", namespace
    ):
        raise ValueError("expected a temporary quota namespace")
    labels = {"experiment": namespace, "app.kubernetes.io/name": PROJECT}
    ns = {
        "apiVersion": "v1",
        "kind": "Namespace",
        "metadata": {
            "name": namespace,
            "labels": {**labels, "pod-security.kubernetes.io/enforce": "restricted"},
        },
    }
    template = _containers()
    pods = []
    for pod, arm in plan()[0].items():
        containers = deepcopy(template)
        caps = limits(arm)
        for item in containers:
            name = item["name"]
            item["resources"]["limits"]["cpu"] = _cpu(caps[name])
            if name != "reader":
                item["resizePolicy"] = [
                    {"resourceName": "cpu", "restartPolicy": "NotRequired"}
                ]
        pods.append(
            {
                "apiVersion": "v1",
                "kind": "Pod",
                "metadata": {
                    "name": pod,
                    "namespace": namespace,
                    "labels": labels.copy(),
                },
                "spec": {
                    "restartPolicy": "Never",
                    "activeDeadlineSeconds": 360,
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


def resize_patch(pod, uid, phase):
    """Require the same Pod, ordered containers and previous limits before any write."""
    if pod not in PODS or type(phase) is not int or phase not in (1, 2):
        raise ValueError("unexpected pod or phase")
    if (
        not isinstance(uid, str)
        or not uid
        or not uid.isprintable()
        or uid.strip() != uid
    ):
        raise ValueError("missing or malformed UID")
    phases = plan()
    previous, target = (limits(phases[i][pod]) for i in (phase - 1, phase))
    tests = [{"op": "test", "path": "/metadata/uid", "value": uid}]
    edits = []
    for index, name in enumerate(NAMES):
        root = f"/spec/containers/{index}"
        path = root + "/resources/limits/cpu"
        tests.append({"op": "test", "path": root + "/name", "value": name})
        tests.append({"op": "test", "path": path, "value": _cpu(previous[name])})
        if previous[name] != target[name]:
            edits.append({"op": "replace", "path": path, "value": _cpu(target[name])})
    return tests + edits
