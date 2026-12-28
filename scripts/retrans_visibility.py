"""Read-only check of a specific kubelet cAdvisor exposition. No raw labels in output."""

from __future__ import annotations

import json
import re
import time
from collections import defaultdict

from scripts import pod_metrics as pm

NODE = "sop-lab-2-control-plane"
APPS = ("frontend", "checkoutservice", "currencyservice")
FAMILY = "container_network_advance_tcp_stats_total"
RX, TX = ("container_network_" + d + "_packets_total" for d in ("receive", "transmit"))
SAMPLE = re.compile(r"([a-zA-Z_:][\w:]*)(?:\{(.*)\})?[ \t]+(\S+)(?:[ \t]+(-?\d+))?")
LABEL = re.compile(r'(\w+)="((?:[^"\\]|\\[\\n"])*)"(?:,|$)')


def need(ok, reason):
    if not ok:
        raise ValueError(reason)


def snapshot(run):
    nodes = json.loads(run("get", "nodes", "-o", "json"))["items"]
    need(
        len(nodes) == 1
        and nodes[0]["metadata"]["name"] == NODE
        and nodes[0]["status"]["nodeInfo"]["kubeletVersion"] == "v1.36.4",
        "node",
    )
    active = {}
    for pod in json.loads(
        run(
            "get",
            "pods",
            "-n",
            "boutique",
            "-l",
            "app in (" + ",".join(APPS) + ")",
            "-o",
            "json",
        )
    )["items"]:
        m, spec, status = pod["metadata"], pod["spec"], pod["status"]
        app = m["labels"]["app"]
        need(
            app in APPS
            and app not in active
            and m["namespace"] == "boutique"
            and not m.get("deletionTimestamp")
            and spec["nodeName"] == NODE
            and not spec.get("hostNetwork")
            and len(status["containerStatuses"]) == len(spec["containers"]) == 1
            and any(
                c["type"] == "Ready" and c["status"] == "True"
                for c in status["conditions"]
            ),
            "pod",
        )
        s = status["containerStatuses"][0]
        need(
            s["ready"] and "running" in s["state"] and s["containerID"] and m["uid"],
            "container",
        )
        active[app] = (m["name"], m["uid"], s["containerID"], s["restartCount"])
    need(
        set(active) == set(APPS) and len({v[0] for v in active.values()}) == len(APPS),
        "replicas",
    )
    return nodes[0]["metadata"]["uid"], active


def labels_of(raw):
    labels = {}
    pos = 0
    while pos < len(raw):
        m = LABEL.match(raw, pos)
        need(m and m[1] not in labels, "label syntax")
        labels[m[1]] = m[2]
        pos = m.end()
    return labels


def scan(text, names):
    need(text.endswith("\n"), "page ending")
    counts = {
        "help": 0,
        "type": 0,
        "family": 0,
        "retranssegs": 0,
        "other_retrans_samples": 0,
        "other_retrans_metadata": 0,
        "cpu": 0,
        "rx": 0,
        "tx": 0,
    }
    by_key = defaultdict(list)
    for line in text.splitlines():
        if line.startswith("#"):
            parts = line.split(maxsplit=3)
            if len(parts) >= 3 and parts[1] in ("HELP", "TYPE"):
                if parts[2] == FAMILY:
                    counts[parts[1].lower()] += 1
                elif "retrans" in line.lower():
                    counts["other_retrans_metadata"] += 1
            continue
        if not line.strip():
            continue
        m = SAMPLE.fullmatch(line)
        need(m, "sample syntax")
        name, raw, value, t = m.groups()
        labels = labels_of(raw or "")
        try:
            value = float(value)
        except ValueError:
            raise ValueError("sample value") from None
        hit = name == FAMILY and labels.get("tcp_state") == "retranssegs"
        if "retrans" in line.lower() and not hit:
            counts["other_retrans_samples"] += 1
        if name == FAMILY:
            counts["family"] += 1
            counts["retranssegs"] += int(hit)
        if name in (pm.USAGE, RX, TX):
            counts[{pm.USAGE: "cpu", RX: "rx", TX: "tx"}[name]] += 1
        pod = labels.get("pod")
        if (
            labels.get("namespace") == "boutique"
            and pod in names
            and (hit or name in (RX, TX) and labels.get("interface") == "eth0")
        ):
            by_key[pod, name].append((labels, value, int(t or 0)))
    need(min(counts[k] for k in ("cpu", "rx", "tx")) > 0, "page controls")
    return counts, by_key


def change(left, right):
    row = {"rows": [len(left), len(right)]}
    if max(row["rows"]) > 1:
        return dict(row, state="ambiguous")
    if min(row["rows"]) < 1:
        return dict(row, state="missing")
    (a, x, t), (b, y, u) = left[0], right[0]
    if a != b or not a.get("id"):
        return dict(row, state="source")
    if not (x.is_integer() and y.is_integer() and 0 <= min(x, y) <= max(x, y) < 2**53):
        return dict(row, state="invalid")
    if not 0 < t < u:
        return dict(row, state="time")
    if x > y:
        return dict(row, state="reset")
    return dict(row, state="ok", delta=int(y - x), span_ms=u - t)


def compare(first, second, apps):
    names = {v[0] for v in apps.values()}
    c1, left = scan(first, names)
    c2, right = scan(second, names)
    a, b = [pm.parse(text, "boutique") for text in (first, second)]
    pods = [{"name": name, "cpu_limit_m": None, "mem_limit_mi": None} for name in names]
    table = pm.table(pods, a, b, 20)
    rows = {
        line.split("|")[1].strip(): line.split("|")[8].strip()
        for line in table.splitlines()[2 : 2 + len(pods)]
    }
    results = {}
    for app, (pod, *_) in apps.items():
        rx, tx, tcp = [change(left[pod, k], right[pod, k]) for k in (RX, TX, FAMILY)]
        ok = all(d.get("delta", 0) > 0 for d in (rx, tx))
        match = rows.get(pod) == f"{rx['delta']}/{tx['delta']}" if ok else None
        results[app] = {
            "rx": rx,
            "tx": tx,
            "retranssegs": tcp,
            "packet_table_matches": match,
        }
    return {
        "pages": [c1, c2],
        "pods": results,
        "tool_accepts_family": FAMILY in pm.WANTED,
    }


def collect(run):
    baseline = snapshot(run)
    endpoint = f"/api/v1/nodes/{NODE}/proxy/metrics/cadvisor"
    first = run("get", "--raw", endpoint)
    end = time.monotonic()
    need(snapshot(run) == baseline, "changed after first")
    time.sleep(max(0, 20 - (time.monotonic() - end)))
    need(snapshot(run) == baseline, "changed before second")
    pause_ms = round((time.monotonic() - end) * 1000)
    second = run("get", "--raw", endpoint)
    need(snapshot(run) == baseline, "changed after second")
    return dict(pause_ms=pause_ms, **compare(first, second, baseline[1]))
