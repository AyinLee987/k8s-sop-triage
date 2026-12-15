"""Estimate context carried by FL query replies originally marked success. Never alter recorded usage."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import holmes_io, trajectory
from triage.query_review import CATEGORIES as _CATEGORIES
from triage.query_review import ERRORS as _ERRORS
from triage.query_review import TOOLS as _TOOLS
from triage.query_review import assess as _assess

_TOKENS = ("tokens_once", "exposure", "reused")


def _index(rows, count):
    """Parallel calls may return in any order. Only the original one-based call number joins these views."""
    if not isinstance(rows, list):
        raise TypeError("invalid call list")
    indexed = {}
    for row in rows:
        call = row.get("call") if isinstance(row, dict) else None
        if type(call) is not int or not 1 <= call <= count or call in indexed:
            raise ValueError("ambiguous call number")
        indexed[call] = row
    return indexed


def analyse(raw):
    """Require exactly one assessment per eligible call, including unclassifiable replies."""
    usage, observations = trajectory_cost.audit(raw)
    trace = trajectory.review(raw)
    calls = raw["tool_calls"]
    costs = _index(observations, len(calls))
    events = _index(trace["events"], len(calls))
    assessed = _index(_assess(raw, trace), len(calls))
    expected = {
        i: item["tool_name"]
        for i, item in enumerate(calls, 1)
        if item["tool_name"] in _TOOLS and item["result"].get("status") == "success"
    }
    turns = usage["llm_calls"]
    if (
        len(costs) != len(calls)
        or len(events) != len(calls)
        or assessed.keys() != expected.keys()
        or type(trace.get("turns")) is not int
        or trace["turns"] != turns
    ):
        raise ValueError("incomplete query accounting")
    rows = []
    for i, tool in expected.items():
        cost, event, item = costs[i], events[i], assessed[i]
        if (
            item.get("kind") != _TOOLS[tool]
            or item.get("category") not in _CATEGORIES
            or type(item.get("args_valid")) is not bool
            or any(entry["tool"] != tool or entry["status"] != "success" for entry in (cost, event))
        ):
            raise ValueError("inconsistent query classification")
        turn = cost["turn"]
        if (
            not 1 <= turn < turns
            or any(type(entry.get("turn")) is not int or entry["turn"] != turn for entry in (cost, event, item))
            or any(
                type(entry.get("visible_from")) is not int or entry["visible_from"] != turn + 1
                for entry in (event, item)
            )
            or cost["uses"] != turns - turn
        ):
            raise ValueError("cannot estimate context for a delayed or misaligned reply")
        rows.append(
            {
                "call": i,
                "turn": turn,
                "visible_from": turn + 1,
                "kind": _TOOLS[tool],
                "category": item["category"],
                **{key: cost[key] for key in _TOKENS},
            }
        )
    return rows


def _totals(rows):
    return {
        "calls": len(rows),
        "runs": len({r["run"] for r in rows}),
        **{key: sum(r[key] for r in rows) for key in _TOKENS},
    }


def _summary(rows):
    # Count distinct investigations in each subtotal directly. A run may occur in multiple categories.
    return {
        "total": _totals(rows),
        "recognized_errors": _totals([r for r in rows if r["category"] in _ERRORS]),
        "by_category": {
            category: _totals([r for r in rows if r["category"] == category]) for category in _CATEGORIES
        },
    }


def reproduce():
    paths = trajectory_cost.sources(trajectory_cost.DEFAULT)
    if tuple(path.name for path in paths) != trajectory_cost.FILES:
        raise ValueError("expected the complete FL pilot")
    rows = []
    for path in paths:
        rows.extend({"run": path.stem, **r} for r in analyse(holmes_io.read_response(path)))
    return {
        "version": 1,
        "runs": len(paths),
        "status": "success",
        "note": "仅统计这两类工具中原状态为 success 的回包。按未压缩消息估算，含消息头。重复携带量已计入累计量，不能据此计算费用。",
        "error_categories": list(_ERRORS),
        "all_tools": _summary(rows),
        "tools": {tool: _summary([r for r in rows if r["kind"] == kind]) for tool, kind in _TOOLS.items()},
        "error_calls": [
            {key: r[key] for key in ("run", "call", "turn", "visible_from", "kind", "category")}
            for r in rows
            if r["category"] in _ERRORS
        ],
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args(argv)
    try:
        if args.out.exists() or args.out.is_symlink():
            cli.error("use a new filename")
        report = reproduce()
        output = json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2)
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(output + "\n")
    except Exception:  # noqa: BLE001 - never print raw data from a record or parser exception
        cli.exit(2, "Cannot verify query exposure. Check the FL cohort and use a new output file.\n")
    print(json.dumps({"runs": report["runs"], "recognized_errors": report["all_tools"]["recognized_errors"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
