"""R176. Bind CPU limits and health results to an isolated crossed RPC scene."""

from __future__ import annotations

import re
from decimal import Decimal

from experiments.business import incident_copy
from experiments.business import slow_control as ctrl
from experiments.business.crossed_rpc_pods import matches_node
from scripts import liveness_projection as probes
from scripts import paired_cfs as pairs
from scripts import pod_metrics as metrics
from scripts.checkout_resource_direct import PREFIX

ROLES = "ABXY"
TYPES = ("Liveness", "Readiness")
RESULTS = ("successful", "failed", "unknown")
COUNTERS = ("nr_throttled", "nr_periods", "usage_usec", "throttled_usec")
QUOTAS = {20, 200, 1000, 1020, 1200}


def require(ok):
    if not ok:
        raise ValueError("unverified crossed RPC observation")


def _inventory(ns, pods, *, node=ctrl.NODE):
    """Keep both container names and full runtime identities, independent of their order."""
    labels = incident_copy.labels(ns)
    require(pods.keys() == set(ROLES))
    rows = {}
    limits = {}
    for role in ROLES:
        pod = pods[role]
        md, spec, status = pod["metadata"], pod["spec"], pod["status"]
        require(md["namespace"] == ns and md["name"] == "rpc-" + role.lower())
        require({**labels, "route": role}.items() <= md["labels"].items())
        require(re.fullmatch("[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", md["uid"]))
        require(
            not md.get("deletionTimestamp")
            and matches_node(spec["nodeName"], node=node)
        )
        require(not spec.get("hostNetwork") and status["phase"] == "Running")
        names = ["client"] if role in "AB" else ["server", "relay"]
        declared = spec["containers"]
        live = status["containerStatuses"]
        require(len(declared) == len(live) == len(names))
        containers = {item["name"]: item for item in declared}
        current = {item["name"]: item for item in live}
        require(containers.keys() == current.keys() == set(names))
        limits[role] = {}
        instances = []
        for name in names:
            c = current[name]
            require(
                c["ready"] is True
                and type(c["restartCount"]) is int
                and c["restartCount"] == 0
            )
            cid = c["containerID"]
            require(re.fullmatch("containerd://[0-9a-f]{64}", cid))
            instances.append([name, cid, 0])
            allowed = (
                {"20m": 20, "200m": 200}
                if name == "server"
                else {"1000m": 1000, "1": 1000}
            )
            cpu = containers[name]["resources"]["limits"]["cpu"]
            require(cpu in allowed)
            if "resources" in c:
                require(allowed.get(c["resources"]["limits"]["cpu"]) == allowed[cpu])
            limits[role][name] = allowed[cpu]
        rows[role] = {
            "host": status["hostIP"],
            "uid": md["uid"],
            "name": md["name"],
            "containers": names,
            "limited": names,
            "instances": instances,
        }
    require(len({p["host"] for p in rows.values()}) == 1 and rows["A"]["host"])
    require(len({p["uid"] for p in rows.values()}) == 4)
    require(len({cid for p in rows.values() for _, cid, _ in p["instances"]}) == 6)
    return rows, limits


def groups(ns, pods, page, *, node=ctrl.NODE):
    """Derive container and Pod directories from verified IDs. Never trust a page as a path."""
    rows, limits = _inventory(ns, pods, node=node)
    host = rows["A"]["host"]
    index = pairs._index((list(rows.values()), {host: page}), ns)
    paths = {}
    for role, pod in rows.items():
        uid = pod["uid"]
        parent = PREFIX + uid.replace("-", "_") + ".slice"
        paths[role] = {
            "parent": ["/sys/fs/cgroup" + parent, sum(limits[role].values())]
        }
        for name, cid, _ in pod["instances"]:
            identity, row = pairs._read(index, pod["name"], name)
            require(identity == (host, uid, cid, 0, True))
            leaf = (
                parent
                + "/cri-containerd-"
                + cid.removeprefix("containerd://")
                + ".scope"
            )
            for metric in (metrics.PERIODS, metrics.THROTTLED):
                ((_, label, _, _),) = row.members[metric]
                require(label == leaf)
            paths[role][name] = ["/sys/fs/cgroup" + leaf, limits[role][name]]
    return paths


def counters(raw, quota_m):
    """Check cpu.max against the declared limit, then parse the same group's cpu.stat."""
    require(type(quota_m) is int and quota_m in QUOTAS and type(raw) is str)
    first, *lines = raw.splitlines()
    require(first.split() == [str(quota_m * 100), "100000"])
    values = {}
    for line in lines:
        name, value = line.split()
        require(re.fullmatch("[a-z][a-z0-9_.]*", name) and name not in values)
        require(re.fullmatch("[0-9]+", value))
        values[name] = int(value)
    require(values.keys() >= set(COUNTERS))
    require(values["nr_throttled"] <= values["nr_periods"])
    require(all(values[name] < 2**53 for name in COUNTERS))
    return [quota_m * 100, 100000, *(values[name] for name in COUNTERS)]


def health(ns, pods, page, *, node=ctrl.NODE):
    """Read only the original service probe outcomes. Keep the kubelet process marker."""
    rows, _ = _inventory(ns, pods, node=node)
    roles = {rows[r]["name"]: r for r in "XY"}
    (marker,) = [
        line
        for line in page.splitlines()
        if line.startswith("process_start_time_seconds ")
    ]
    _, epoch = marker.split()
    require(re.fullmatch(r"[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]{1,3})?", epoch))
    require(0 < Decimal(epoch) < 2**53)
    samples = {}
    for line in page.splitlines():
        if not line.startswith(probes.RESULT + "{"):
            continue
        _, labels, value = probes.parse(line)
        if (
            labels["namespace"] != ns
            or labels["pod"] not in roles
            or labels["container"] != "server"
        ):
            continue
        role = roles[labels["pod"]]
        kind = labels["probe_type"]
        if kind == "Startup":
            continue
        result = labels.get("result")
        require(
            labels.keys() == probes.KEYS | {"pod_uid", "result"}
            and labels["pod_uid"] == rows[role]["uid"]
        )
        require(
            kind in TYPES and result in RESULTS and (role, kind, result) not in samples
        )
        require(0 <= value < 2**53 and value == int(value))
        samples[role, kind, result] = int(value)
    out = {"epoch": epoch}
    for role in "XY":
        out[role] = {
            kind: [samples.get((role, kind, result), 0) for result in RESULTS]
            for kind in TYPES
        }
        require(all(sum(v) > 0 for v in out[role].values()))
    return out
