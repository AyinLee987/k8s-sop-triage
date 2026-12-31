"""R412. Check endpoint visibility on the first mixed Telecom day, without loading raw traces onto disk."""

import csv
import io
import itertools
import re
import time
from bisect import bisect_right
from collections import Counter
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from urllib.request import Request, urlopen

from scripts import harness_session as h

DOC = Path(__file__).resolve().parents[1] / "docs" / "TELECOM_COVERAGE.json"
DIGEST = "a9c29c68e7f0b0a37fac614eca65a7b7cb35e69139468ca7bedcbed5b1d956be"
REV = "7a29a7c3600cc07b7760a6c5097d36ac8573f039"
BASE = "https://huggingface.co/datasets/cdreetz/OpenRCA/resolve/" + REV + "/Telecom/"
DAY = "2020-04-11"
ROOT = "telemetry/" + DAY.replace("-", "_") + "/"
FILES = {
    "events": (
        "record.csv",
        3030,
        "a98aa504db6604d6008dc815d3a30babb96caedc199bffcaf70b6677da2f65e2",
    ),
    "pod": (
        ROOT + "metric/metric_container.csv",
        2118854,
        "b7764731a86364cdd2d16f63fb14bc0e48571f0079b6df424171cb13de371249",
    ),
    "service": (
        ROOT + "metric/metric_service.csv",
        11777056,
        "a8af8349c6419e98333f586d4584e20a330544ed11136670eecdf6167f4a8d2b",
    ),
    "trace": (
        ROOT + "trace/trace_span.csv",
        1165827254,
        "4a75e1ac9430d7b19b14f77dd985bef9e3252c46b59c8b2afa5dae9bcda788dd",
    ),
}
ZONE = timezone(timedelta(hours=8))
WIDTH = 600_000
CALLS = (
    "callType,startTime,elapsedTime,success,traceId,id,pid,cmdb_id,dsName,serviceName"
)
COLUMNS = "itemid,name,bomc_id,timestamp,value,cmdb_id"
BUDGET = 135 * 2**30 // 100 - 32 * 2**20
BLOCK = 32 * 2**20


def need(ok):
    if not ok:
        raise ValueError("Telecom coverage invariant")


class Source:
    def __init__(self):
        self.remaining = BUDGET

    def blocks(self, key):
        path, size, expected = FILES[key]
        dig = sha256()
        for start in range(0, size, BLOCK):
            stop = min(start + BLOCK, size)
            request = Request(
                BASE + path,
                headers={
                    "Range": f"bytes={start}-{stop - 1}",
                    "Accept-Encoding": "identity",
                },
            )
            for attempt in range(3):
                need(self.remaining >= stop - start)
                self.remaining -= stop - start
                try:
                    with urlopen(request, timeout=60) as response:
                        need(
                            response.status == 206
                            and response.headers.get("Content-Range")
                            == f"bytes {start}-{stop - 1}/{size}"
                        )
                        chunk = response.read(stop - start + 1)
                    if len(chunk) != stop - start:
                        raise OSError("short range")
                    break
                except OSError:
                    if attempt == 2:
                        raise
                    time.sleep(2**attempt)
            dig.update(chunk)
            yield chunk
        need(dig.hexdigest() == expected)

    def rows(self, key):
        return (row for row in csv.reader(lines(self.blocks(key))) if row)


def lines(blocks):
    carry = b""
    for b in blocks:
        stream = io.BytesIO(b)
        for line in stream:
            raw = carry + line
            if raw.endswith(b"\n"):
                yield raw.decode("utf8")
                carry = b""
            else:
                carry = raw
                need(len(carry) < 65536)
    if carry:
        yield carry.decode("utf8")


def times(rows):
    need(next(rows) == ["level", "reason", "component", "timestamp", "datetime"])
    day = []
    all_times = []
    for _, _, _, ts, when in rows:
        instant = datetime.fromtimestamp(int(ts), ZONE)
        need(instant.strftime("%Y-%m-%d %H:%M:%S") == when)
        t = int(ts) * 1000
        all_times.append(t)
        if when.startswith(DAY):
            day.append(t)
    need(len(all_times) == 51 and len(day) == 6 and len(day) == len(set(day)))
    return {
        f"d{i:02}": (cut, sum(abs(t - cut) < WIDTH * 2 for t in all_times) > 1)
        for i, cut in enumerate(sorted(day), 1)
    }


def zones(stamps):
    return sorted(
        (cut + (j - 1) * WIDTH, k, j) for k, (cut, _) in stamps.items() for j in (0, 1)
    )


def metrics(rows, kind, bounds):
    import math

    need(next(rows) == COLUMNS.split(","))
    obs = {}
    pattern = re.compile(r"docker_\d{3}" if kind == "pod" else r"db_\d{3}")
    n = 0
    for _, _, _, t, val, who in rows:
        n += 1
        need(pattern.fullmatch(who) and math.isfinite(float(val)))
        t = int(t)
        by = obs.setdefault(who, {})
        for lo, k, j in bounds:
            if lo <= t < lo + WIDTH:
                by.setdefault((k, j), set()).add(t)
    return n, obs


def traces(rows, bounds, pods, dbs):
    need(next(rows) == CALLS.split(","))
    spans = [(z[0], z[1], z[2]) for z in bounds]
    lo = [x[0] for x in spans]
    fast = all(b - a >= WIDTH for a, b in itertools.pairwise(lo))
    calls = Counter()
    pairs = Counter()
    kinds = Counter()
    bad = 0
    min_start = max_start = None
    for fields in rows:
        need(len(fields) == 10)
        kind, start, elapsed = fields[:3]
        kinds[kind] += 1
        if not start.isdecimal() or not re_duration(elapsed):
            bad += 1
            continue
        start = int(start)
        ms = float(elapsed)
        min_start = start if min_start is None else min(min_start, start)
        max_start = start if max_start is None else max(max_start, start)
        done = start + ms
        last = bisect_right(lo, done) - 1
        if last < 0 or done >= lo[last] + WIDTH:
            continue
        a, b = fields[7:9]
        while last >= 0 and done < lo[last] + WIDTH:
            _, k, j = spans[last]
            calls[k, j] += 1
            if kind == "JDBC" and a in pods and b in dbs:
                pairs[k, j, a, b] += 1
            if fast:
                break
            last -= 1
    need(min_start is not None)
    return (
        {
            "kinds": dict(sorted(kinds.items())),
            "invalid_time": bad,
            "start_extent": [min_start, max_start],
        },
        calls,
        pairs,
    )


re_duration = re.compile(r"[0-9]{1,12}(?:[.][0-9]+)?").fullmatch


def collect():
    source = Source()
    typed = times(source.rows("events"))
    bounds = zones(typed)
    np, pods = metrics(source.rows("pod"), "pod", bounds)
    ns, dbs = metrics(source.rows("service"), "service", bounds)
    meta, calls, pairs = traces(source.rows("trace"), bounds, pods, dbs)
    combined = {**pods, **dbs}
    windows = {}
    for k, (cut, overlap) in typed.items():
        windows[k] = {
            "overlap": overlap,
            "metrics": {
                a: [len(by.get((k, j), ())) for j in (0, 1)]
                for a, by in sorted(combined.items())
            },
            "pairs": [
                [a, b, pairs[k, 0, a, b], pairs[k, 1, a, b]]
                for a in sorted(pods)
                for b in sorted(dbs)
                if pairs[k, 0, a, b] + pairs[k, 1, a, b]
            ],
            "calls": [calls[k, 0], calls[k, 1]],
        }
    return {
        "revision": REV,
        "inputs": {k: sha for k, (_, _, sha) in FILES.items()},
        "metric_rows": [np, ns],
        "trace": meta,
        "cuts": {k: t for k, (t, _) in typed.items()},
        "windows": windows,
    }


def verified():
    packet = h.get(DOC)
    need(h.digest(packet) == DIGEST and packet["revision"] == REV)
    need(packet["inputs"] == {k: v[2] for k, v in FILES.items()})
    return packet
