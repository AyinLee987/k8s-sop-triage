"""R173. Derive fixed currency replica CFS paths and verify quota counters offline."""

from __future__ import annotations

import re

from experiments.business.currency_probe_pair import PODS, QUOTAS
from scripts import paired_cfs as pairs
from scripts import pod_metrics as metrics
from scripts.checkout_resource_direct import PREFIX

WATCH = "AB"


def require(condition):
    if not condition:
        raise ValueError("invalid currency replica CPU reading")


def _scope(namespace, batch):
    require(type(namespace) is str and re.fullmatch("sop-copy-[a-f0-9]{12}", namespace))
    require(type(batch) is int and batch in QUOTAS)


def scoped(namespace, batch, pods, page):
    """Check the batch's live CPU limits before keeping the R169 inventory format."""
    _scope(namespace, batch)
    require(pods.keys() == set(WATCH) and type(page) is str)
    inventory = []
    for side in WATCH:
        pod = pods[side]
        md = pod["metadata"]
        (server,) = pod["spec"]["containers"]
        (instance,) = pod["status"]["containerStatuses"]
        require(md["namespace"] == namespace and md["name"] == PODS[side])
        require(not md.get("deletionTimestamp"))
        require(instance["name"] == server["name"] == "server")
        require(server["resources"]["limits"]["cpu"] == f"{QUOTAS[batch][side]}m")
        require(type(instance["restartCount"]) is int and instance["restartCount"] == 0)
        require(instance["ready"] is True)
        inventory.append(
            {
                "uid": md["uid"],
                "name": md["name"],
                "host": pod["status"]["hostIP"],
                "containers": ["server"],
                "limited": ["server"],
                "instances": [["server", instance["containerID"], 0]],
            }
        )
    host = inventory[0]["host"]
    require(host and all(p["host"] == host for p in inventory))
    require(len({p["uid"] for p in inventory}) == len(WATCH))
    prefix = tuple(m + "{" for m in (metrics.PERIODS, metrics.THROTTLED, metrics.USAGE))
    lines = [
        line
        for line in page.splitlines()
        if line.startswith(prefix) and f'namespace="{namespace}"' in line
    ]
    require(lines and sum(map(len, lines)) < 1024**2)
    return [inventory, {host: "\n".join(lines) + "\n"}]


def paths(namespace, batch, snapshot):
    """Build paths solely from Pod and container identity. Metric labels must agree."""
    _scope(namespace, batch)
    inventory, pages = snapshot
    require(len(inventory) == len(WATCH) and len(pages) == 1)
    require(len({p["uid"] for p in inventory}) == len(WATCH))
    index = pairs._index(snapshot, namespace)
    output = {}
    for side, pod in zip(WATCH, inventory, strict=True):
        require(pod["name"] == PODS[side])
        require(pod["containers"] == pod["limited"] == ["server"])
        require(len(pod["instances"]) == 1)
        identity, row = pairs._read(index, pod["name"], "server")
        host, uid, cid, restarts, limited = identity
        require(host in pages and limited and restarts == 0)
        require(re.fullmatch("[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", uid))
        require(re.fullmatch("containerd://[a-f0-9]{64}", cid))
        group = (
            PREFIX
            + uid.replace("-", "_")
            + ".slice/cri-containerd-"
            + cid.removeprefix("containerd://")
            + ".scope"
        )
        for metric in (metrics.PERIODS, metrics.THROTTLED):
            ((_, label, _, _),) = row.members[metric]
            require(group == label)
        root = "/sys/fs/cgroup" + group
        output[side] = (root + "/cpu.max", root + "/cpu.stat")
    require(len(set(output.values())) == len(WATCH))
    return output


def levels(batch, side):
    """Observed in this lab only. Return [declared mCPU, container µs, Pod µs, period µs]."""
    require(type(batch) is int and batch in QUOTAS and side in PODS)
    requested = QUOTAS[batch][side]
    measured = {25: 3000, 200: 20000}[requested]
    return [requested, measured, measured, 100000]


def parse(batch, side, text):
    """Require verified container and Pod cpu.max lines followed by container cpu.stat."""
    _, limit, parent, period = levels(batch, side)
    require(type(text) is str)
    first, second, *lines = text.strip().splitlines()
    require(first.split() == [str(limit), str(period)])
    require(second.split() == [str(parent), str(period)])
    values = {}
    for line in lines:
        name, value = line.split()
        require(
            re.fullmatch("[a-z][a-z0-9_.]*", name)
            and re.fullmatch("[0-9]+", value)
            and name not in values
        )
        values[name] = int(value)
    names = ("nr_throttled", "nr_periods", "usage_usec")
    require(values.keys() >= set(names))
    require(values["nr_throttled"] <= values["nr_periods"])
    require(all(values[name] < 2**53 for name in names))
    return [values[name] for name in names]
