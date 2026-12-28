"""Explain the lab's read-only liveness continuity gate. No client and no credentials."""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite

from scripts.liveness_projection import epoch


@dataclass(frozen=True)
class Reading:
    # Existing guard predicates, followed by fields checked for exact equality.
    tests: dict[str, bool]
    identity: dict[str, object]
    started: float


def old(first, before, after, wall):
    return (
        all(before.tests.values())
        and all(after.tests.values())
        and (after.identity, after.started)
        == (first.identity, first.started)
        == (before.identity, before.started)
        and 0 < before.started < wall
    )


def guard(first, before, after, wall):
    """Report every applicable cause, keeping the first successful baseline fixed."""
    issues = []
    for stage, reading in [("before", before), ("after", after)]:
        issues.extend(stage + "." + k for k, v in reading.tests.items() if not v)
    for phase, x, y in [("since", first, before), ("within", before, after)]:
        for k in sorted(set(x.identity) | set(y.identity)):
            if (
                k not in x.identity
                or k not in y.identity
                or x.identity[k] != y.identity[k]
            ):
                issues.append(phase + "." + k)
        if x.started != y.started:
            issues.append(phase + ".started")
    if not 0 < before.started < wall:
        issues.append("clock.range")
    if old(first, before, after, wall) != (not issues):
        raise ValueError("decision changed")
    return issues


def unpack_node(nodes, expected):
    checks = {"single_node": len(nodes) == 1}
    details = {}
    if not checks["single_node"]:
        return checks, details
    obj = nodes[0]
    state = obj["status"]
    checks.update(
        {
            "name": obj["metadata"]["name"] == expected,
            "version": state["nodeInfo"]["kubeletVersion"] == "v1.36.4",
            "ready": [x["status"] for x in state["conditions"] if x["type"] == "Ready"]
            == ["True"],
        }
    )
    details.update(uid=obj["metadata"]["uid"], boot=state["nodeInfo"]["bootID"])
    return checks, details


TARGETS = {
    "cart": ("cartservice", "server", 7070, "grpc", 10),
    "redis": ("redis-cart", "redis", 6379, "tcpSocket", 5),
}


def unpack_pod(group, expected, route):
    checks = {"single_pod": len(group) == 1}
    details = {}
    if not checks["single_pod"]:
        return checks, details
    obj = group[0]
    meta = obj["metadata"]
    spec = obj["spec"]
    state = obj["status"]
    _, container, port, kind, period = TARGETS[route]
    checks.update(
        {
            "node": spec["nodeName"] == expected,
            "running": state["phase"] == "Running",
            "active": not meta.get("deletionTimestamp"),
            "namespace": meta["namespace"] == "boutique",
            "single_container": len(spec["containers"])
            == len(state["containerStatuses"])
            == 1,
        }
    )
    if not checks["single_container"]:
        return checks, details
    c = spec["containers"][0]
    s = state["containerStatuses"][0]
    probe = c["livenessProbe"]
    config = probe.get(kind, {})
    started = s["state"].get("running", {}).get("startedAt")
    checks.update(
        {
            "name": c["name"] == s["name"] == container,
            "ready": bool(s["ready"]),
            "started_at": bool(started),
            "id_set": bool(s.get("containerID")),
            "period": probe["periodSeconds"] == period,
            "port": config.get("port") == port,
            "pod_host": not config.get("host"),
            "timeout": probe["timeoutSeconds"] == 1,
        }
    )
    details.update(
        pod=meta["name"],
        uid=meta["uid"],
        container=c["name"],
        cid=s.get("containerID"),
        restarts=s["restartCount"],
        launch=started,
        image=s["imageID"],
    )
    return checks, details


def extract(nodes, pods, expected, started):
    if not isfinite(started):
        raise ValueError("nonfinite start")
    checks = {}
    identity = {}

    def add(prefix, parts):
        for source, out in zip(parts, (checks, identity), strict=True):
            out.update({prefix + "." + field: v for field, v in source.items()})

    add("node", unpack_node(nodes, expected))
    checks["targets"] = len(pods) == 2
    for route, (name, *_) in TARGETS.items():
        group = [p for p in pods if p["metadata"]["labels"]["app"] == name]
        add(route, unpack_pod(group, expected, route))
    return Reading(checks, identity, started)


def auxiliary(page):
    rows = [
        ln for ln in page.splitlines() if ln.startswith("process_start_time_seconds ")
    ]
    if not rows:
        return None, "absent"
    if len(rows) > 1:
        return None, "duplicate"
    try:
        return epoch(page), "ok"
    except ValueError:
        return None, "invalid"
