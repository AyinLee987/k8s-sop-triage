"""Bind a calibration window to one set of active Boutique Pod instances."""

from __future__ import annotations

from dataclasses import dataclass, field

from triage.cpu_sweep import _BAD, NS, SweepError, _check, _unique, _values
from triage.holmes_io import parse_object


@dataclass(frozen=True)
class Reading:
    pod_ready: bool
    app_ready: bool
    restarts: int
    instance: tuple[str, str] = field(repr=False)


@dataclass(frozen=True)
class Sample:
    replica_set: str
    pods: dict[str, Reading]

    def eligible(self):
        return all(row.pod_ready and row.app_ready and row.restarts == 0 for row in self.pods.values())

    def describe(self):
        return ", ".join(
            f"pod={p.pod_ready} app={p.app_ready} restarts={p.restarts}" for p in self.pods.values()
        )


def _items(calibration, kind):
    wanted = calibration.service
    response = calibration.runner.run(["-n", NS, "get", kind, "-l", "app=" + wanted, "-o", "json"], 20)
    _check(response.ok and not response.timed_out, "cannot verify calibration resources")
    result = parse_object(response.stdout)
    _check(
        type(result["items"]) is list and not result.get("metadata", {}).get("continue"), "incomplete list"
    )
    for obj in result["items"]:
        meta = obj["metadata"]
        _check(
            meta["namespace"] == NS
            and meta["labels"]["app"] == wanted
            and obj["kind"] == {"pods": "Pod", "replicasets": "ReplicaSet"}[kind]
            and type(meta["uid"]) is str
            and meta["uid"].strip(),
            "resource identity mismatch",
        )
        if not meta.get("deletionTimestamp"):
            yield obj


def _owner(obj, kind, uid):
    (owner,) = [c for c in obj["metadata"]["ownerReferences"] if c.get("controller") is True]
    _check(owner["kind"] == kind and owner["uid"] == uid, "unexpected owning controller")


def sample(calibration):
    """Refuse unrelated label matches, mixed rollouts, missing evidence or a stale CPU limit."""
    target = calibration.verify()
    try:
        replicas = target.spec["replicas"]
        (active,) = [rs for rs in _items(calibration, "replicasets") if rs["spec"]["replicas"] != 0]
        _owner(active, "Deployment", target.uid)
        _check(active["spec"]["replicas"] == replicas, "partial rollout")
        owner = active["metadata"]["uid"]
        rows = {}
        for pod in _items(calibration, "pods"):
            _owner(pod, "ReplicaSet", owner)
            uid = pod["metadata"]["uid"]
            _check(uid not in rows, "duplicate Pod")
            containers = pod["spec"]["containers"]
            main = containers[_unique(containers, calibration.name)]
            _check(_values(main) == target.values, "Pod CPU settings differ from the requested limit")
            status = pod["status"]
            states = status["containerStatuses"]
            state = states[_unique(states, calibration.name)]
            (ready,) = [c["status"] for c in status["conditions"] if c["type"] == "Ready"]
            count = state["restartCount"]
            _check(
                ready in ("True", "False")
                and type(state["ready"]) is bool
                and type(count) is int
                and count >= 0,
                "unverified readiness or restart count",
            )
            container_id = state.get("containerID") or ""
            started = ((state.get("state") or {}).get("running") or {}).get("startedAt") or ""
            _check(type(container_id) is str and type(started) is str, "invalid container identity")
            if state["ready"]:
                _check(container_id.strip() or started.strip(), "missing running container identity")
            rows[uid] = Reading(
                ready == "True" and status["phase"] == "Running",
                state["ready"],
                count,
                (container_id, started),
            )
        _check(len(rows) == replicas, "unexpected active Pod count")
        calibration.verify()
        return Sample(owner, rows)
    except _BAD:
        raise SweepError("missing or inconsistent ReplicaSet, Pod or container evidence") from None


def verify_window(before, after):
    _check(
        before.replica_set == after.replica_set and before.pods.keys() == after.pods.keys(),
        "Pod instances changed during the probe",
    )
    if not before.eligible() or not after.eligible():
        return False
    _check(
        all(row.instance == after.pods[uid].instance for uid, row in before.pods.items()),
        "business container changed during the probe",
    )
    return True
