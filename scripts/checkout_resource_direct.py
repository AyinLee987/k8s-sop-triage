"""Validate read-only replica CPU intervals without relying on wall-clock alignment."""

from __future__ import annotations

import re

from scripts import checkout_resource_window as resource

WATCH = resource.WATCH
PODS = resource.replay.PODS
require = resource.require
PREFIX = (
    "/kubelet.slice/kubelet-kubepods.slice/kubelet-kubepods-burstable.slice/"
    "kubelet-kubepods-burstable-pod"
)
TIMES = ("stable", "launch", "succeeded", "closed", "removed", "finish")


def paths(namespace, snapshot):
    """Construct paths from server identities. Do not use a metric label as a path."""
    require(re.fullmatch(r"sop-copy-[a-f0-9]{12}", namespace))
    inventory, pages = snapshot
    require(len(inventory) == len(WATCH))
    index = resource.pairs._index(snapshot, namespace)
    result = {}
    for k, pod in zip(WATCH, inventory, strict=True):
        require(
            pod["name"] == PODS[k] and pod["limited"] == pod["containers"] == ["server"]
        )
        identity, series = resource.pairs._read(index, pod["name"], "server")
        host, uid, cid, restarts, limited = identity
        require(set(pages) == {host} and restarts == 0 and limited)
        require(re.fullmatch("[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", uid))
        require(re.fullmatch("containerd://[a-f0-9]{64}", cid))
        group = (
            PREFIX
            + uid.replace("-", "_")
            + ".slice/cri-containerd-"
            + cid.split("://")[1]
            + ".scope"
        )
        for metric in (resource.metrics.PERIODS, resource.metrics.THROTTLED):
            ((_, label, _, _),) = series.members[metric]
            require(group == label)
        root = "/sys/fs/cgroup" + group
        result[k] = (root + "/cpu.max", root + "/cpu.stat")
    require(len(set(result.values())) == len(WATCH))
    return result


def parse(k, text):
    require(k in resource.QUOTAS)
    first, *lines = text.strip().splitlines()
    require(first.split() == [str(resource.QUOTAS[k] * 100), "100000"])
    values = {}
    for line in lines:
        name, value = line.split()
        require(
            re.fullmatch(r"[a-z][a-z0-9_.]*", name)
            and re.fullmatch(r"[0-9]+", value)
            and name not in values
        )
        values[name] = int(value)
    require(values.keys() >= {"nr_periods", "nr_throttled", "usage_usec"})
    return [values[name] for name in ("nr_throttled", "nr_periods", "usage_usec")]


def validate(window):
    require(window.keys() == {*TIMES, "stage", "first", "last"})
    require(type(window["stage"]) is int and 1 <= window["stage"] <= 11)
    times = [window[t] for t in TIMES]
    require(all(type(t) is int and 0 <= t < 2**53 for t in times))
    start, launch, done, closed, removed, finish = times
    require(start < launch < done < closed < removed < finish)
    require(launch - start >= 20 * 10**9)
    for field, lower, upper in (("first", start, launch), ("last", removed, finish)):
        table = window[field]
        require(type(table) is dict and table.keys() == set(WATCH))
        prev = lower
        for key in WATCH:
            point = table[key]
            require(
                type(point) is list
                and len(point) == 5
                and all(type(v) is int and 0 <= v < 2**53 for v in point)
            )
            a, b, h, p, _ = point
            require(prev <= a < b <= upper and h <= p)
            prev = b
    pages = {}
    for k in WATCH:
        a, b, h0, p0, u0 = window["first"][k]
        c, d, h1, p1, u1 = window["last"][k]
        require(0 <= h1 - h0 <= p1 - p0 and p1 > p0 and u1 >= u0)
        pages[k] = {
            "quota_m": resource.QUOTAS[k],
            "hits": h1 - h0,
            "periods": p1 - p0,
            "span_ns": [c - b, d - a],
            "usage_us": u1 - u0,
            "lead_ns": [launch - b, launch - a],
            "tail_ns": [c - done, d - done],
        }
    return pages


def verify(namespace, record, raw, live):
    """Validate provenance on the private host, retaining only counters and offsets."""
    require(raw["stage"] == record["stage"] == live["stage"])
    require(raw["start"][0] == raw["stop"][0])
    require(paths(namespace, raw["start"]) == paths(namespace, raw["stop"]))
    for k, pod in zip(WATCH, raw["start"][0], strict=True):
        for field in ("first", "last"):
            require(parse(k, raw["source"][field][k]) == live[field][k][2:])
        for when in ("before", "after"):
            probe = record[when]["values"][k]
            require(
                probe["uid"] == pod["uid"]
                and probe["namespace"] == namespace
                and probe["pod"] == pod["name"]
            )
    return validate(live)
