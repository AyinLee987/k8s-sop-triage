"""Offline CFS views from two trusted cAdvisor scrapes and two pod_metrics.list_pods inventories.

No collection or agent hooks. The caller supplies (inventory, {hostIP: text}) per observation.
Only regular declared containers are in scope. Outputs are private, keyed by Pod and container.
"""

from __future__ import annotations

import re
from collections import defaultdict

from scripts import cfs_counters as counters
from scripts import pod_metrics as pm


def _index(observation, namespace):
    pods, texts = observation
    inventory = {}
    owners = defaultdict(set)
    for pod in pods:
        name = pod["name"]
        names = set(pod["containers"])
        limited = set(pod["limited"])
        instances = {n: (cid, count) for n, cid, count in pod["instances"]}
        if (
            not name
            or name in inventory
            or not names
            or len(names) != len(pod["containers"])
            or not limited <= names
            or len(limited) != len(pod["limited"])
            or len(instances) != len(pod["instances"])
        ):
            raise ValueError("ambiguous Pod inventory")
        inventory[name] = (pod.get("host"), pod.get("uid"), names, limited, instances)
        for container, (cid, _) in instances.items():
            if cid:
                owners[pod.get("host"), cid].add((name, container))
    samples = defaultdict(dict)
    claims = defaultdict(set)
    for host, raw in texts.items():
        for key, row in pm.parse(
            raw, namespace, by_container=True, exact_cfs=True
        ).items():
            pod, container = key.split("/")
            samples[pod, container][host] = row
            for metric in (pm.PERIODS, pm.THROTTLED, pm.USAGE):
                for _, group, *_ in row.members.get(metric, {}):
                    if group:
                        claims[host, group].add(key)
    return inventory, samples, claims, owners, set(texts)


def _read(index, pod, name):
    inventory, samples, claims, owners, hosts = index
    if pod not in inventory or name not in inventory[pod][2]:
        raise counters._Unmeasured("not_declared")
    host, uid, _, limited, instances = inventory[pod]
    cid, restarts = instances.get(name, (None, None))
    if not (
        host
        and uid
        and type(restarts) is int
        and restarts >= 0
        and re.fullmatch(r"(containerd|cri-o|docker)://[0-9a-f]{64}", cid or "")
    ):
        raise counters._Unmeasured("unknown_instance")
    if host not in hosts:
        raise counters._Unmeasured("host_unavailable")
    if len(owners[host, cid]) != 1:
        raise counters._Unmeasured("ambiguous_series")
    incoming = samples.get((pod, name), {})
    if incoming and set(incoming) != {host}:
        raise counters._Unmeasured("wrong_source")
    row = incoming.get(host, {})
    if not row.keys() & {pm.PERIODS, pm.THROTTLED} and not getattr(row, "invalid", ()):
        raise counters._Unmeasured(
            "missing_metric" if name in limited else "no_quota_sample"
        )
    groups = set()
    for metric in (pm.PERIODS, pm.THROTTLED):
        members = counters._members(row, metric)
        if len(members) != 1:
            raise counters._Unmeasured("ambiguous_series")
        ((owner, group, cpu, interface),) = members
        if (
            owner != name
            or not group
            or cpu
            or interface
            or len(claims[host, group]) != 1
        ):
            raise counters._Unmeasured("ambiguous_series")
        groups.add(group)
    runtime, token = cid.split("://")
    prefix = {"docker": "docker", "cri-o": "crio", "containerd": "cri-containerd"}[
        runtime
    ]
    valid_leaf = {token, f"{prefix}-{token}.scope"}
    if len(groups) != 1 or next(iter(groups)).split("/")[-1] not in valid_leaf:
        raise counters._Unmeasured("wrong_instance")
    if pm.USAGE in row.invalid or any(
        k[1] not in groups for k in row.members.get(pm.USAGE, {})
    ):
        raise counters._Unmeasured("conflicting_cpu")
    return (host, uid, cid, restarts, name in limited), row


def _member(before, after, pod, name):
    a, left = _read(before, pod, name)
    b, right = _read(after, pod, name)
    if a != b:
        raise counters._Unmeasured("identity_changed")
    n, d = counters._period_counts(left, right)
    p0, p1, t0, t1 = next(iter(counters._pairs(left, right, pm.PERIODS).values()))
    h0, h1, *_ = next(iter(counters._pairs(left, right, pm.THROTTLED).values()))
    if max(p1, h1) >= 2**53:
        raise counters._Unmeasured("unsafe_integer")
    if not 946684800000 <= t0 < t1 < 4102444800000:
        raise counters._Unmeasured("bad_time_unit")
    return {
        "first": [t0, int(h0), int(p0)],
        "last": [t1, int(h1), int(p1)],
        "counts": [n, d],
        "status": "ok" if d else "no_periods",
    }


def paired(namespace, first, last):
    """Derive separate windows and a stricter simultaneous total. Points are [epoch_ms, hits, periods]."""
    before, after = _index(first, namespace), _index(last, namespace)
    out = {}
    for pod in sorted(before[0].keys() | after[0].keys()):
        names = set()
        for index in (before, after):
            if pod in index[0]:
                names.update(index[0][pod][2])
        rows = {}
        for name in sorted(names):
            try:
                rows[name] = _member(before, after, pod, name)
            except counters._Unmeasured as exc:
                rows[name] = {"status": str(exc)}
        current = out[pod] = {"members": rows, "status": "incomplete"}
        if any(p == pod and c not in names for i in (before, after) for p, c in i[1]):
            current["status"] = "undeclared_container"
            continue
        if not all("counts" in row for row in rows.values()):
            continue
        spans = {(row["first"][0], row["last"][0]) for row in rows.values()}
        if len(spans) != 1:
            current["status"] = "different_windows"
            continue
        n, d = map(sum, zip(*(row["counts"] for row in rows.values()), strict=True))
        current.update(
            status="ok" if d else "no_periods",
            window_ms=list(spans.pop()),
            counts=[n, d],
        )
    return out
