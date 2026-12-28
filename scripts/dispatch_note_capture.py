"""Capture a bounded read-only lab2 comparison. Persist only aggregated counts."""

import argparse
import csv
import hashlib
import json
import re
import subprocess
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from triage.frontend_events import boutique_row
from triage.holmes_io import parse_object
from triage.log_time import NS, timestamp_ns

COLUMNS = ("task", "period", "count", "slow", "errors", "peak_ms")
PERIODS = ("older", "recent")
TASKS = ("checkout", "product")
SLOW = 180


def require(ok):
    if not ok:
        raise ValueError("source audit failed")


def parse(logs, pod, cut):
    start = cut - 120 * NS
    stamps = []
    seen = {}
    groups = {(k, p): [] for k in TASKS for p in PERIODS}
    stats = Counter()
    for line in logs.splitlines():
        stamp, _, s = line.partition(" ")
        t = timestamp_ns(stamp)
        require(t is not None)
        stamps.append(t)
        if not start <= t < cut:
            continue
        stats["lines"] += 1
        if s == "env platform is either empty or invalid":
            stats["platform"] += 1
            continue
        row = parse_object(s)
        require(boutique_row(row, pod))
        if row.get("message") != "request complete":
            continue
        stats["completed"] += 1
        key = row["http.req.id"]
        require(type(key) == str and key.strip())
        if key in seen:
            require(seen[key] == line)
            stats["duplicate"] += 1
            continue
        seen[key] = line
        path = row["http.req.path"]
        method = row["http.req.method"]
        if method == "POST" and path == "/cart/checkout":
            task = "checkout"
        elif method == "GET" and re.fullmatch("/product/[^/?]+", path):
            task = "product"
        else:
            continue
        status = row["http.resp.status"]
        latency = row["http.resp.took_ms"]
        require(type(status) == int and 100 <= status <= 599)
        require(type(latency) == int and 0 <= latency <= 60000)
        groups[task, PERIODS[int(t >= cut - 60 * NS)]].append((status, latency))
    require(stamps and min(stamps) < start and max(stamps) >= cut)
    rows = []
    for (task, period), items in groups.items():
        rows.append(
            (
                task,
                period,
                len(items),
                sum(ms >= SLOW for _, ms in items),
                sum(code >= 400 for code, _ in items),
                max((ms for _, ms in items), default=None),
            )
        )
    return rows, dict(stats)


def query(*args):
    cfg = Path(__file__).resolve().parents[1] / ".local/clusters/sop-lab-2/kubeconfig"
    cmd = [
        "kubectl.exe",
        f"--kubeconfig={cfg}",
        "--context=kind-sop-lab-2",
        "--request-timeout=10s",
    ]
    if args[0] != "config":
        cmd += ["-n", "boutique", "--as=system:serviceaccount:diag-system:diag-agent"]
    result = subprocess.run(
        cmd + list(args), capture_output=True, check=False, timeout=15
    )
    require(not result.returncode and len(result.stdout) < 16 * 1024**2)
    return result.stdout.decode("utf8")


def identity():
    require(
        query(
            "config", "view", "--minify", "-o", "jsonpath={.clusters[0].cluster.server}"
        ).strip()
        == "https://127.0.0.1:65228"
    )
    (pod,) = parse_object(query("get", "pods", "-l", "app=frontend", "-o", "json"))[
        "items"
    ]
    (container,) = pod["status"]["containerStatuses"]
    meta = pod["metadata"]
    require(
        meta["namespace"] == "boutique"
        and re.fullmatch(r"frontend-[a-z0-9]+-[a-z0-9]+", meta["name"])
    )
    require(
        container["name"] == "server"
        and container["ready"] is True
        and not meta.get("deletionTimestamp")
    )
    return (
        meta["name"],
        meta["uid"],
        container["containerID"],
        container["restartCount"],
        timestamp_ns(container["state"]["running"]["startedAt"]),
    )


def snapshot(folder):
    who = identity()
    cut = (int(time.time()) - 8) * NS
    start = datetime.fromtimestamp(cut // NS - 132, tz=UTC).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    require(who[-1] < cut - 132 * NS)
    reads = []
    for _ in range(2):
        text = query(
            "logs",
            who[0],
            "-c",
            "server",
            "--timestamps",
            "--tail=-1",
            "--since-time=" + start,
        )
        rows, stats = parse(text, who[0], cut)
        selected = "\n".join(
            x
            for x in text.splitlines()
            if cut - 120 * NS <= timestamp_ns(x.partition(" ")[0]) < cut
        )
        reads.append((rows, stats, hashlib.sha256(selected.encode()).digest()))
    require(reads[0] == reads[1] and who == identity())
    folder.mkdir(parents=True)
    with (folder / "counts.csv").open("x", encoding="utf8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(COLUMNS)
        w.writerows(rows)
    with (folder / "audit.json").open("x", encoding="utf8") as file:
        json.dump({"cut": cut, "stats": stats, "reads": 2}, file)
    return rows, stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    opt = parser.parse_args()
    print(snapshot(opt.folder))
