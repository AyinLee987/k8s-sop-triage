"""Project preselected kubelet liveness observations. Never invoke a client or load credentials."""

from __future__ import annotations

import argparse
import csv
import itertools
import json
import math
import re
import sys
from decimal import Decimal
from pathlib import Path

from scripts.liveness_windows import Frame, paired, reconcile, validate, window

PAPER = Path(__file__).resolve().parents[1] / "docs" / "LIVENESS_SAMPLES.csv"
KEYS = {"namespace", "pod", "probe_type", "container"}
PREFIX = "prober_probe_duration_seconds_"
OUTCOMES = {"successful": "success", "unknown": "unknown", "failed": "failed"}
RESULT = "prober_probe_total"
MEASURES = {"0.1": "le", "+Inf": "inf"}
KNOWN = {RESULT, PREFIX + "sum", PREFIX + "count", PREFIX + "bucket"}
LINE = re.compile(r"([a-z_]+)\{([^}]+)\} ([^ ]+)")
LABEL = re.compile(r'([a-z_]+)="([^"\\]+)"(?:,|$)')
ARMS = ("cart", "redis")


def parse(line):
    match = LINE.fullmatch(line)
    if not match:
        raise ValueError("malformed probe")
    name, raw, number = match.groups()
    pos = 0
    labels = {}
    for m in LABEL.finditer(raw):
        if m.start() != pos or m[1] in labels:
            raise ValueError("invalid label")
        labels[m[1]] = m[2]
        pos = m.end()
    if pos != len(raw) or raw.endswith(",") or not KEYS <= labels.keys():
        raise ValueError("missing or ambiguous labels")
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]{1,3})?", number):
        raise ValueError("invalid sample")
    return name, labels, Decimal(number)


def project(page, *, pod, container, uid, namespace="boutique"):
    """One complete Prometheus text response for the studied version, no merging across pages."""
    target = {
        "namespace": namespace,
        "pod": pod,
        "container": container,
        "probe_type": "Liveness",
    }
    out = {}
    for raw in page.splitlines():
        if raw.split("{", 1)[0] not in KNOWN:
            continue
        name, labels, value = parse(raw)
        if any(labels[k] != v for k, v in target.items()):
            continue
        if name == RESULT:
            if labels.pop("pod_uid", None) != uid:
                raise ValueError("unbound result")
            field = OUTCOMES.get(labels.pop("result", None))
        elif name == PREFIX + "bucket":
            limit = labels.pop("le", None)
            if limit not in MEASURES:
                if (
                    limit
                    and re.fullmatch(r"\d+(?:\.\d+)?", limit)
                    and Decimal(limit) != Decimal("0.1")
                ):
                    continue
                raise ValueError("unknown bucket form")
            field = MEASURES[limit]
        else:
            field = "total" if name == PREFIX + "sum" else "count"
        if not field or field in out or labels != target:
            raise ValueError("duplicate or unsupported series")
        if field == "total":
            if not math.isfinite(float(value)) or value >= 2**53:
                raise ValueError("invalid seconds")
            out[field] = float(value)
        else:
            if value != int(value) or value >= 2**53:
                raise ValueError("invalid counter")
            out[field] = int(value)
    if not {"success", "le", "inf", "count", "total"} <= out.keys():
        raise ValueError("missing required measurement")
    return {"failed": None, "unknown": None, **out}


def epoch(page):
    values = [
        x.split()
        for x in page.splitlines()
        if x.startswith("process_start_time_seconds ")
    ]
    if len(values) != 1 or len(values[0]) != 2:
        raise ValueError("ambiguous kubelet epoch")
    value = float(values[0][1])
    if not math.isfinite(value) or value <= 0:
        raise ValueError("invalid kubelet epoch")
    return value


TIMING = ("pods_before", "read_start", "read_end", "epoch_after", "pods_after")
VALUES = (
    "restarts",
    "uid",
    "cid",
    "success",
    "failed",
    "unknown",
    "count",
    "total",
    "le",
    "inf",
)
FIELDS = ("sample", "route", "node", "epoch", "wall_ms", *TIMING, *VALUES)


def convert(folder):
    """Convert only operator projections, never ingest a full metrics dump here."""
    files = sorted(folder.glob("snapshot-*.json"))
    if not 1 <= len(files) <= 3 or [p.name for p in files] != [
        f"snapshot-{i}.json" for i in range(1, len(files) + 1)
    ]:
        raise ValueError("expected an unbroken prefix of the scheduled capture")
    for number in range(1, len(files) + 1):
        item = json.loads(
            (folder / f"snapshot-{number}.json").read_text(encoding="utf-8")
        )
        if item["sample"] != number or set(item["routes"]) != set(ARMS):
            raise ValueError("missing target")
        timing = dict(zip(TIMING, item["checks_ms"], strict=True))
        for route in ARMS:
            data = item["routes"][route]
            if set(data) != set(VALUES):
                raise ValueError("unexpected snapshot fields")
            row = {
                "sample": number,
                "route": route,
                "node": item["node"],
                "epoch": item["epoch"],
                "wall_ms": round(item["wall"] * 1000),
                **timing,
                **data,
            }
            yield {key: str(v) if v is not None else "" for key, v in row.items()}


def projected(row):
    if (
        set(row) != set(FIELDS)
        or row["route"] not in ARMS
        or not all(type(v) is str for v in row.values())
    ):
        raise ValueError("bad projection")
    for key in ("node", "epoch", "uid", "cid"):
        if not re.fullmatch("[0-9a-f]{24}", row[key]):
            raise ValueError("unbound snapshot")
    route = row["route"]
    x = Frame(
        node=row["node"],
        epoch=row["epoch"],
        pod=route,
        uid=row["uid"],
        container="server" if route == "cart" else "redis",
        cid=row["cid"],
        restarts=int(row["restarts"]),
        at=int(row["read_start"]),
        success=int(row["success"]),
        failed=int(row["failed"]) if row["failed"] else None,
        unknown=int(row["unknown"]) if row["unknown"] else None,
        count=int(row["count"]),
        total=float(row["total"]),
        le=int(row["le"]),
        inf=int(row["inf"]),
    )
    validate(x)
    reconcile(x.count, x.le, x.inf, x.total, x.success + (x.unknown or 0))
    return x


def verify(rows):
    if len(rows) not in (2, 4, 6):
        raise ValueError("expected up to three paired projections")
    frames = [[], []]
    for n in range(len(rows) // 2):
        pair = rows[n * 2 : n * 2 + 2]
        for i, r in enumerate(pair):
            x = projected(r)
            if (r["sample"], r["route"]) != (str(n + 1), ARMS[i]):
                raise ValueError("unexpected projection order")
            if any(r[k] != pair[0][k] for k in (*TIMING, "wall_ms")):
                raise ValueError("different scrape pages")
            events = tuple(int(r[k]) for k in TIMING)
            if (
                events[0] < 0
                or sorted(events) != list(events)
                or events[1] >= events[2]
            ):
                raise ValueError("invalid scrape bounds")
            if n:
                prev = rows[2 * (n - 1) + i]
                elapsed = int(r["wall_ms"]) - int(prev["wall_ms"])
                if x.identity != frames[i][0].identity:
                    raise ValueError("workload or process changed")
                if (
                    events[0] <= int(prev["pods_after"])
                    or abs(elapsed - (x.at - frames[i][-1].at)) > 1000
                ):
                    raise ValueError("overlap or clock discontinuity")
            frames[i].append(x)
        a, b = frames[0][-1], frames[1][-1]
        if a.clock != b.clock or a.uid == b.uid or a.cid == b.cid:
            raise ValueError("not distinct targets on one page")
    if len(rows) < 6:
        return [
            {"status": "incomplete", "pages": len(rows) // 2, "comparison": "withheld"},
            *[
                {
                    "route": lane,
                    "cumulative_count": series[-1].count,
                    "cumulative_above_100ms": series[-1].count - series[-1].le,
                }
                for lane, series in zip(ARMS, frames, strict=True)
            ],
        ]
    comparison = paired(*frames)
    report = []
    for lane, series, result in zip(ARMS, frames, comparison, strict=True):
        for k, (a, b) in enumerate(itertools.pairwise(series), 1):
            stats = {"route": lane, "interval": k, "elapsed_ms": b.at - a.at}
            try:
                count, slow, seconds = window(a, b)
                stats.update(
                    observed=count,
                    above_100ms=slow,
                    mean_ms=round(seconds * 1000 / count, 4),
                )
            except ValueError as exc:
                stats["reason"] = str(exc)
            report.append(stats)
        report.append({"route": lane, "compare": result.reason or result.state})
    return report


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--input", type=Path)
    cli.add_argument("--csv", action="store_true")
    args = cli.parse_args()
    if args.input:
        records = list(convert(args.input))
    else:
        with PAPER.open(encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            if tuple(reader.fieldnames or ()) != FIELDS:
                raise ValueError("column mismatch")
            records = list(reader)
    report = verify(records)
    if args.csv:
        writer = csv.DictWriter(sys.stdout, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(records)
    else:
        for r in report:
            print(json.dumps(r))


if __name__ == "__main__":
    main()
