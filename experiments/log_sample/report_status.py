"""Compare unchanged grouped entries with an optional, explicitly scoped completion-only citation."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from experiments.log_sample import report_cases
from experiments.log_sample import report_replay as replay
from triage import log_guide, retained_requests, trajectory


def _compare(raw):
    report = trajectory.parse_report(raw)
    rows, bodies, requests = retained_requests.inspect(raw)
    pods = [raw["tool_calls"][row["call"] - 1]["result"]["params"]["pod_name"] for row in rows]
    lines = [body.splitlines() for body in bodies]
    first = frozenset(
        (p, i) for p, group in enumerate(lines) for i in range(max(0, len(group) - 10), len(group))
    )
    before = log_guide.locate(raw, include_status=False)
    after = log_guide.locate(raw)
    if before != after:
        replay._require(after is not None)
        note, pointers = after
        base = before[0]["entries"] if before else []
        replay._require(note["entries"][:-1] == base and note["entries"][-1]["kind"] == "status")
        replay._require(pointers[:-1] == (before[1] if before else ()))
    proposals = []
    positions = []
    for enabled in (False, True):
        extra = frozenset(replay._guide(raw, rows, lines, first, include_status=enabled))
        view = replay.Display(first, extra, replay._size(lines, extra))
        replay._require(not first & extra and len(extra) <= 20 and view.size <= 4096)
        edit = replay._bounded(report["not_causes"][0], pods, rows, requests, view)
        replay._validate_revision(raw, report, edit, rows, view)
        proposals.append(edit)
        positions.append(view)
    old, new = positions
    replay._require(old.extra <= new.extra and len(new.extra - old.extra) <= 1)
    replay._require(not proposals[0] or proposals[0] == proposals[1])
    return proposals, new.size - old.size, len(new.extra - old.extra)


def audit():
    bank = report_cases.cases()
    pending = [_compare(c.raw) for c in bank]
    counts = Counter()
    for case, (edits, cost, added) in zip(bank, pending, strict=True):
        counts["cases"] += 1
        counts["extra_bytes"] += cost
        counts["supplements"] += added
        counts["expected"] += int(case.expected is True)
        counts["protected"] += int(case.expected is False)
        counts["unsupported"] += int(case.expected is None)
        for name, edit in zip(("base", "current"), edits, strict=True):
            counts[name + "_revised"] += int(bool(edit))
            if edit:
                replay._require(case.expected is True and (edit.call, edit.lines) in case.witness)
        if added:
            replay._require(len(edits[1].lines) == 1 and "错误日志" not in edits[1].text)
    return {"version": 1, "counts": dict(counts)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    data = audit()
    with args.out.open("x", encoding="utf8", newline="\n") as stream:
        json.dump(data, stream, sort_keys=True, indent=2)
        stream.write("\n")
    print(json.dumps(data["counts"]))


if __name__ == "__main__":
    main()
