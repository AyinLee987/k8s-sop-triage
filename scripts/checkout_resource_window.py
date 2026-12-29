"""Capture and check CFS windows from eight single-container service replicas.

Only a trusted collector calls the cluster. Here the inputs are two cAdvisor
responses, two verified inventories, and same-node wall and monotonic brackets.
"""

from __future__ import annotations

from itertools import pairwise

from scripts import checkout_receiver_replay as replay
from scripts import paired_cfs as pairs
from scripts import pod_metrics as metrics

WATCH = replay.WATCH
MILLI = 1_000_000
MARGIN = 20 * MILLI
QUOTAS = {k: 300 if k == "T" else 200 for k in WATCH}


def require(ok):
    if not ok:
        raise ValueError("invalid service resource interval")


def scoped(namespace, pods, page):
    """Store only metrics of this replica. Require real container identifiers."""
    require(type(namespace) is str and namespace and set(WATCH) <= pods.keys())
    inventory = []
    for key in WATCH:
        item = pods[key]
        md = item["metadata"]
        (container,) = item["spec"]["containers"]
        (instance,) = item["status"]["containerStatuses"]
        require(md["namespace"] == namespace and md["name"] == replay.PODS[key])
        require(container["name"] == instance["name"] == "server")
        require(container["resources"]["limits"]["cpu"] == f"{QUOTAS[key]}m")
        require(instance["restartCount"] == 0 and instance["ready"] is True)
        inventory.append(
            {
                "uid": md["uid"],
                "name": md["name"],
                "host": item["status"]["hostIP"],
                "containers": ["server"],
                "limited": ["server"],
                "instances": [["server", instance["containerID"], 0]],
            }
        )
    host = inventory[0]["host"]
    require(host and {x["host"] for x in inventory} == {host})
    require(len({x["uid"] for x in inventory}) == len(WATCH))
    prefix = tuple(m + "{" for m in (metrics.PERIODS, metrics.THROTTLED, metrics.USAGE))
    lines = [
        s
        for s in page.splitlines()
        if s.startswith(prefix) and f'namespace="{namespace}"' in s
    ]
    require(lines and sum(len(s) for s in lines) < 1024**2)
    return [inventory, {host: "\n".join(lines) + "\n"}]


def drift(item):
    """Each clock read is separated from a monotonic sample by a known bracket."""
    ticks = item["clocks"]
    require(len(ticks) == 26)
    visible = ticks[2:]
    offsets = []
    for before, w0, m1, m2, w1, after in visible:
        require(all(type(v) is int for v in (before, w0, m1, m2, w1, after)))
        require(0 <= before and 0 <= after and m1 < m2)
        offsets.extend([w0 - m1, w0 - m1 + before, w1 - m2 - after, w1 - m2])
    return max(offsets) - min(offsets)


def bounds(item):
    require(drift(item) <= MARGIN)
    visible = item["clocks"][2:]
    require(all(tick[1] < tick[4] for tick in visible))
    require(all(a[4] < b[1] for a, b in pairwise(visible)))
    return visible[0][1], visible[-1][4]


def validate(item, window):
    """Verify the released relative counters without access to namespace or UTC."""
    require(
        window.keys()
        == {"stage", "ready", "remove_before", "remove_after", "end", "series"}
    )
    require(type(window["stage"]) is int and window["stage"] == item["stage"])
    first, last = bounds(item)
    start, off, clear, end = (
        window[k] for k in ("ready", "remove_before", "remove_after", "end")
    )
    require(all(type(t) is int for t in [start, off, clear, end]))
    require(start < first < last < off <= clear < end)
    require(window["series"].keys() == set(WATCH))
    pages = {}
    for key, values in window["series"].items():
        require(type(values) is list and len(values) == 2)
        require(
            all(
                type(z) is list and len(z) == 3 and all(type(x) is int for x in z)
                for z in values
            )
        )
        (t0, h0, p0), (t1, h1, p1) = values
        require(0 <= h0 <= p0 < p1 < 2**53 and 0 <= h1 - h0 <= p1 - p0)
        require(
            0 <= start <= t0 and t0 + MARGIN <= first and last + MARGIN <= t1 <= end
        )
        require((t1 - t0) % MILLI == 0)
        pages[key] = {
            "quota_m": QUOTAS[key],
            "hits": h1 - h0,
            "periods": p1 - p0,
            "span_ms": (t1 - t0) // MILLI,
            "lead_ms": (first - t0) // MILLI,
            "tail_ms": (t1 - last) // MILLI,
            "after_removal_ms": max(0, t1 - clear) // MILLI,
        }
    return pages


def release(item, raw, origin):
    """Map the two raw snapshots to the same relative axis as checkout clocks."""
    first, last = raw["start"], raw["stop"]
    require(first[0] == last[0] and len(first[0]) == len(WATCH))
    namespace = item["before"]["values"]["A"]["namespace"]
    collected = pairs.paired(namespace, first, last)
    require(set(collected) == {replay.PODS[k] for k in WATCH})
    sheet = {}
    for key, entry in zip(WATCH, first[0], strict=True):
        name = replay.PODS[key]
        require(entry["name"] == name)
        for when in ("before", "after"):
            identity = item[when]["values"][key]
            require(
                identity["namespace"] == namespace
                and identity["pod"] == name
                and identity["uid"] == entry["uid"]
            )
        s = collected[name]
        require(s["status"] == "ok")
        server = s["members"]["server"]
        require(server["status"] == "ok" and s["counts"] == server["counts"])
        sheet[key] = [
            [t * MILLI - origin, n, d] for t, n, d in [server["first"], server["last"]]
        ]
    window = {
        "stage": raw["stage"],
        "series": sheet,
        **{
            k: raw[k] - origin
            for k in ("ready", "remove_before", "remove_after", "end")
        },
    }
    validate(item, window)
    return window
