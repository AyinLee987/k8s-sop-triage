"""Pinned, read-only metrics and a V4 ticket from one already collected frontend window."""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from datetime import datetime
from types import SimpleNamespace

from scripts import pod_metrics as pm
from scripts.holmes_pilot import build_prompt
from triage import boutique, holmes_io, remediate, traffic_scope

NODE = "sop-lab-2-control-plane"
SCRAPE = ("get", "--raw", f"/api/v1/nodes/{NODE}/proxy/metrics/cadvisor")
_NAMES = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_LABELS = re.compile(
    r"(?<![a-z0-9])F[LVT]\d{2}(?![a-z0-9])|RELEASE_TAG|PAYMENT_SERVICE_ADDR|\b(?:inject|answer|ground_truth)\b",
    re.IGNORECASE,
)


def _require(ok):
    if not ok:
        raise ValueError("invalid incident measurement")


def _namespace(namespace):
    _require(
        isinstance(namespace, str)
        and _NAMES.fullmatch(namespace)
        and not _LABELS.search(namespace)
    )


def _inventory(raw, namespace):
    pods = {}
    for item in holmes_io.parse_object(raw)["items"]:
        meta, spec, status = item["metadata"], item["spec"], item["status"]
        name = meta["name"]
        _require(re.fullmatch("[a-z0-9-]+-[a-z0-9]+-[a-z0-9]+", name))
        app = name.rsplit("-", 2)[0]
        _require(
            meta["namespace"] == namespace
            and meta["uid"]
            and not meta.get("deletionTimestamp")
            and spec["nodeName"] == NODE
            and app not in pods
            and status["phase"] == "Running"
        )
        containers = spec["containers"]
        names = [c["name"] for c in containers]
        instances = sorted(
            (c["name"], c["containerID"], c["restartCount"])
            for c in status["containerStatuses"]
            if c["ready"] is True and c["state"].get("running") is not None
        )
        _require(
            names
            and len(set(names)) == len(names)
            and sorted(names) == [n for n, _, _ in instances]
            and all(cid for _, cid, _ in instances)
        )
        limits = [c.get("resources", {}).get("limits", {}) for c in containers]
        cpu = [pm.cpu_m(limit.get("cpu")) for limit in limits]
        memory = [pm.mem_mi(limit.get("memory")) for limit in limits]
        pods[app] = {
            "name": name,
            "uid": meta["uid"],
            "instances": instances,
            "start": datetime.fromisoformat(status["startTime"]).timestamp(),
            "containers": names,
            "limited": [n for n, c in zip(names, cpu, strict=True) if c],
            "cpu_limit_m": sum(cpu) if all(cpu) else None,
            "mem_limit_mi": sum(memory) if all(memory) else None,
        }
    _require(set(pods) == boutique.SERVICES)
    return sorted(pods.values(), key=lambda p: p["name"])


def metrics(namespace: str, call: Callable[..., str]) -> str:
    """Only two fixed read operations. Validate pod and container identities across the wait."""
    _namespace(namespace)
    listing = ("get", "pods", "-n", namespace, "-o", "json")
    pods = _inventory(call(*listing), namespace)
    start = time.monotonic()
    first = pm.parse(call(*SCRAPE), namespace)
    time.sleep(22)
    second = pm.parse(call(*SCRAPE), namespace)
    elapsed = time.monotonic() - start
    _require(pods == _inventory(call(*listing), namespace))
    now = time.time()
    for p in pods:
        name = p["name"]
        _require(name in first and name in second)
        p["age_s"] = now - p["start"]
    return pm.table(pods, first, second, elapsed)


class _Frozen:
    """Never run a kubectl command. Serve the one exact application log to the V4 observer."""

    def __init__(self, frontend):
        self.text = frontend

    def _run(self, args, timeout):
        _require(args[2:5] == ["logs", "-l", "app=frontend"] and self.text is not None)
        text, self.text = self.text, None
        return SimpleNamespace(ok=True, stdout=text)


def observation(frontend: str, elapsed: int) -> dict:
    """Measure a completed snapshot once. The host supplies the time span, not the polling delay."""
    _require(type(elapsed) is int and elapsed > 0 and isinstance(frontend, str))
    obs = remediate.observe(_Frozen(frontend), "", min_seconds=0, max_seconds=0)
    obs.update(seconds=elapsed, seconds_basis=traffic_scope.ELAPSED)
    _require(remediate.reliable_observation(obs))
    return obs


def ticket(
    namespace: str, symptom: str, frontend: str, elapsed: int, table: str
) -> str:
    """Caller supplies only the user complaint and measured table, never a scenario object."""
    _namespace(namespace)
    _require(
        all(
            isinstance(text, str) and text.strip() and not _LABELS.search(text)
            for text in (symptom, table)
        )
    )
    _require(len(symptom.splitlines()) == 1)
    text = build_prompt(
        {"symptom": symptom}, namespace, "prod", observation(frontend, elapsed), "v4"
    )
    return text + "\n\n以下是本次实时测得的 Pod 汇总指标。\n" + table
