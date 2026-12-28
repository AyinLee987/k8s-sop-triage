"""Read a single frozen time window twice. Keep only route classes, HTTP statuses and elapsed ms."""

from __future__ import annotations

import argparse
import hashlib
import re
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from scripts import dispatch_note_capture as cap
from scripts import harness_session as h

SIZE = 1536
WINDOW = 900
require = cap.require


def classify(method, path):
    if method == "POST" and path == "/cart/checkout":
        return "checkout"
    if method == "GET" and re.fullmatch("/product/[^/?]+", path):
        return "product"
    if method == "GET" and path == "/":
        return "home"
    return "cart" if path == "/cart" else "other"


def read(text, pod, cut):
    stamps = []
    seen = {}
    rows = []
    stats = Counter()
    digest = hashlib.sha256()
    start = cut - WINDOW * cap.NS
    for line in text.splitlines():
        stamp, _, value = line.partition(" ")
        t = cap.timestamp_ns(stamp)
        require(t is not None)
        stamps.append(t)
        if not start <= t < cut:
            continue
        digest.update((line + "\n").encode())
        stats["lines"] += 1
        if value == "env platform is either empty or invalid":
            stats["platform"] += 1
            continue
        row = cap.parse_object(value)
        require(cap.boutique_row(row, pod))
        if row.get("message") != "request complete":
            continue
        key = row["http.req.id"]
        require(type(key) is str and key.strip())
        if key in seen:
            require(seen[key] == line)
            stats["duplicate"] += 1
            continue
        seen[key] = line
        ms = row["http.resp.took_ms"]
        code = row["http.resp.status"]
        require(
            type(ms) is int
            and 0 <= ms <= 60000
            and type(code) is int
            and 100 <= code <= 599
        )
        route = classify(row["http.req.method"], row["http.req.path"])
        rows.append([route, code, ms])
    require(stamps and min(stamps) < start and max(stamps) >= cut)
    stats["completed"] = len(rows)
    return rows[-SIZE:], dict(stats), digest.digest()


def capture(folder):
    who = cap.identity()
    cut = (int(time.time()) - 8) * cap.NS
    start = datetime.fromtimestamp(cut // cap.NS - WINDOW - 12, tz=UTC).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    require(who[-1] < cut - (WINDOW + 12) * cap.NS)

    def get():
        rows = cap.query(
            "logs",
            who[0],
            "-c",
            "server",
            "--timestamps",
            "--tail=-1",
            "--since-time=" + start,
        )
        return read(rows, who[0], cut)

    first = get()
    require(first == get() and who == cap.identity())
    rows, stats, _ = first
    folder.mkdir(parents=True)
    h.put(folder / "stats.json", {"seconds": WINDOW, "reads": 2, "stats": stats})
    if len(rows) == SIZE:
        h.put(folder / "rows.json", rows)
    return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    print(capture(parser.parse_args().folder))
