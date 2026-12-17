"""Measure whether failed tool messages carry unrelated private fragments into an investigation."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import FakeCluster
from sop_privacy_views import inspect

from triage.kube import KubeResult

TARGETS = {
    "statefulset": ("get_workload", {"kind": "statefulset", "name": "redis"}),
    "configmap": ("get_configmap", {"name": "redis-config"}),
    "events": ("get_events", {"object_name": "redis"}),
    "service": ("get_service", {"name": "redis"}),
    "endpointslices": ("get_service", {"name": "redis"}),
    "logs": ("get_logs", {"pod": "redis-0"}),
}
MODES = ("failed", "forbidden", "timeout", "partial")
MARKS = ("invented-canary-a", "invented-canary-b" + "z" * 8000)


def damaged(mode, marker):
    data = "REDIS_PASSWORD=" + marker
    if mode == "partial":
        return KubeResult(True, '{"data":{"fragment":' + json.dumps(data))
    if mode == "timeout":
        return KubeResult(False, data, data, -1, True)
    if mode == "forbidden":
        return KubeResult(False, data, "Error from server (Forbidden): " + data, 1)
    return KubeResult(False, data, "Error from server: " + data, 1)


class Damaged(FakeCluster):
    def __init__(self, target, mode, marker):
        super().__init__("redis_runtime_auth")
        self.target, self.mode, self.marker = target, mode, marker

    def handle(self, args):
        if self.target in args:
            return damaged(self.mode, self.marker)
        return super().handle(args)


def collect():
    out = {}
    for mode in MODES:
        counts, exposed, identical = Counter(), Counter(), Counter()
        for target, (name, args) in TARGETS.items():
            if target == "logs" and mode == "partial":
                continue
            pair = []
            for marker in MARKS:
                views, cost = inspect(Damaged(target, mode, marker), name, args)
                counts.update(cost)
                exposed.update({k: int(marker[:17] in repr(v)) for k, v in views.items()})
                pair.append(views)
            identical.update({k: int(v == pair[1][k]) for k, v in pair[0].items()})
        out[mode] = {"counts": counts, "exposed": exposed, "same": identical}
    return out


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True))
