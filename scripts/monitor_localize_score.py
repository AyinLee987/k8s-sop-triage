"""R229. Verify first and top-three locations separately from the reasons offered."""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path

from scripts import checkout_duration_scan as rule
from scripts import monitor_localize as t

h, need = t.h, t.need
DOC = t.gap.trial.ROOT / "MONITOR_LOCALIZE.json"
DIGEST = "c409397c41a4b5a843db3b0b4be9a5b9d92008abd2bf238b64025a1ef62cd4be"
REASONS = {"median", "slow", "span"}
LABELS = REASONS | {"scope", "sources", "local", "overreach", "false_alarm", "other"}


def history(base):
    records = t.recover(base)
    findings = {}
    for key, r in records.items():
        if r["issue"]:
            continue
        folder = base / key
        result = h.decode((folder / "events.jsonl").read_bytes(), folder, False)[
            "result"
        ]
        for item, mark in zip(result["findings"], r["marks"], strict=True):
            need(h.digest(item) == mark[-1])
            findings[mark[-1]] = item
    return records, findings


def simple():
    outcomes = {}
    for (name, version), paper in t.sources().items():
        prose = "\n".join(s[4:] for s in paper["text"].splitlines())
        outcomes[name + "/" + version] = rule.scan(prose, paper["ticket"])
    return outcomes


def project(records):
    return {
        k: {field: v[field] for field in ("marks", "usage", "issue", "time")}
        for k, v in records.items()
    }


def grade(job, marks, labels):
    name, version, arm, repeat = job
    need(arm in tuple(t.ARMS) and repeat in (1, 2))
    target = name == t.FOCUS
    counts = Counter(assigned=1, valid=int(marks is not None))
    if marks is None:
        return counts
    need(len(marks) <= 3)
    counts["alerts"] = len(marks)
    counts["ordered"] = int([m[0] for m in marks] == sorted(m[0] for m in marks))
    events = set()
    for i, (line, verified, refs, digest) in enumerate(marks):
        codes = labels[digest]
        need(
            type(verified) is bool
            and type(line) is int
            and type(codes) is list
            and len(set(codes)) == len(codes)
        )
        need(
            codes and set(codes) <= LABELS and ("other" not in codes or len(codes) == 1)
        )
        counts["cited"] += int(verified)
        if not verified:
            continue
        if "false_alarm" in codes:
            events.add("false_alarm")
        if not target:
            continue
        if line < 23:
            events.add("earlier")
        if version == "original" and set(codes) & REASONS:
            events.add("evidence_anywhere")
        if line in (4, 20, 23, 27, 45):
            events.add(f"line_{line}")
        if line not in (23, 27):
            continue
        events.add("located")
        if not i:
            events.add("first_location")
        if line == 27 and "scope" in codes:
            events.add("cross")
        if "sources" in codes and {21, 26} <= set(refs):
            events.add("pages")
        if "overreach" in codes:
            events.add("overreach")
        if version == "original" and set(codes) & REASONS:
            events.add("proved")
            if not i:
                events.add("first_proof")
            if "local" in codes and "overreach" not in codes:
                events.add("limited_fix")
    counts.update(events)
    return counts


def summarize(data):
    jobs = t.plan()
    records, labels = data["runs"], data["labels"]
    need(records.keys() == jobs.keys())
    need(
        {mark[-1] for r in records.values() for mark in r["marks"] or []}
        == labels.keys()
    )
    groups = {}
    usage = Counter()
    for k, job in jobs.items():
        r = records[k]
        need(bool(r["issue"]) == (r["marks"] is None))
        stats = grade(job, r["marks"], labels)
        groups.setdefault(job[1], {}).setdefault(job[2], Counter()).update(stats)
        usage.update(ms=round(r["time"] * 1000))
        if r["usage"]:
            n, out, cached = r["usage"]
            usage.update(input=n, output=out, cached=cached)
    return {"groups": groups, "usage": dict(usage)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=Path)
    args = parser.parse_args()
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    if args.runs:
        need(
            project(history(args.runs)[0]) == data["runs"]
            and simple() == data["baseline"]
        )
    print(h.encode(summarize(data)))
