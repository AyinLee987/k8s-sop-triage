"""Audit visible selection and display losses on the two digest-checked tool histories."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import log_dispatch_coverage as audit

from scripts import log_handoff_view as view
from triage import holmes_io, log_handoff


def _require(ok):
    if not ok:
        raise ValueError("unverified display count")


def _trace(messages, calls):
    raw = audit._tool_record(messages, calls)
    report = log_handoff.inspect(raw)
    _require(report and report["version"] == 2)
    requests, replies = holmes_io.completed_tools(messages)
    issued = {
        c["id"]: i
        for i, c in enumerate(
            (req for m in messages for req in m.get("tool_calls") or ()), 1
        )
    }
    returned = {cid: i for i, cid in enumerate(replies, 1)}
    _require(issued.keys() == requests.keys() == returned.keys())
    log_calls = {
        n for n, c in enumerate(calls, 1) if c["tool_name"] == "fetch_pod_logs"
    }
    pages = report["rows"]
    _require(len(pages) == len(log_calls) and {r["call"] for r in pages} == log_calls)
    for row in pages:
        call = calls[row["call"] - 1]
        cid = call["tool_call_id"]
        row.update(issued=issued[cid], returned=returned[cid])
        if row["state"] in ("error", "unverified"):
            _require("losses" not in row)
            continue
        losses = row["losses"]
        _require(all(type(v) is int and v >= 0 for v in losses.values()))
        _require(sum(losses.values()) + row["shown"] + row["omitted"] == row["total"])
        _require(row["shown"] + row["omitted"] == row["available"])
        _require(call["result"]["status"] == ("success" if row["shown"] else "no_data"))
    return pages


def run():
    groups = {
        "试跑": (audit.pilots._tools(raw) for _, raw in audit.pilots._verified()),
        "学习": audit.archive._records(),
    }
    runs = []
    for name, records in groups.items():
        for n, (messages, calls) in enumerate(records, 1):
            label = "单次告警" if name == "学习" and n == 25 else f"{name} {n:02d}"
            runs.append(
                {
                    "name": label,
                    "tool_only": True,
                    "claims": None,
                    "pages": _trace(messages, calls),
                }
            )
    rows = [r for run in runs for r in run["pages"]]
    _require(len(runs) == 63 and len(rows) == 1387)
    literal = [r for r in rows if r.get("literal_include") or r.get("literal_exclude")]
    exclusion = [r for r in literal if r["literal_exclude"] and r["losses"]["exclude"]]
    counts = {
        "traces": len(runs),
        "calls": len(rows),
        "states": Counter(r["state"] for r in rows),
        "verified": sum("losses" in r for r in rows),
        "display_only": sum(bool(r.get("display_only")) for r in rows),
        "with_clipping_details": sum("clipping" in r for r in rows),
        "literal": len(literal),
        "literal_both": sum(
            r["literal_include"] and r["literal_exclude"] for r in literal
        ),
        "literal_exclusion_removed": Counter(r["state"] for r in exclusion),
        "literal_exclusion_zero": sum(
            r["literal_exclude"] and not r["losses"]["exclude"] for r in literal
        ),
        "pages_with_losses": {
            k: sum(bool(r["losses"][k]) for r in rows if "losses" in r)
            for k in ("include", "exclude", "time")
        },
    }
    return runs, counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    try:
        runs, counts = run()
        if args.out:
            _require(args.out.suffix.lower() == ".html")
            page = view.render(runs)
            with args.out.open("x", encoding="utf8", newline="\n") as output:
                output.write(page)
        print(json.dumps(counts, sort_keys=True))
    except (OSError, *audit.pilots._INVALID):
        parser.exit(2, "Could not verify the tool-only handoff.\n")
