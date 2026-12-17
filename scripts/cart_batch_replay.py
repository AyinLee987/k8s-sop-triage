"""Replay cart lookup plans on the fixed FL pilot. Count proposed calls, never execute them."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import tool_coach_replay, trajectory_cost
from triage import cart_decision, holmes_io

_BUDGETS = range(5)
_COUNTS = (
    "positions",
    "targets",
    "candidates",
    "duplicates",
    "prior",
    "redundant",
    "selected",
    "covered",
    "pending",
)
_INVALID = (ValueError, TypeError, IndexError, KeyError, AttributeError, OverflowError, RecursionError)


def _require(valid):
    if not valid:
        raise ValueError("invalid cart decision replay")


def _freeze(messages):
    """A budget applies once per assistant decision, across all newly visible replies."""
    turns, rows = 0, []
    for i, message in enumerate(messages):
        if message["role"] != "assistant":
            continue
        turns += 1
        options = []
        for budget in _BUDGETS:
            plan = cart_decision.preview(messages[:i], budget=budget)
            if plan is None:
                continue
            info = plan.summary
            # Never serialize the plan, a free-form summary, or any tool arguments.
            _require(type(info["decision"]) is int and info["decision"] == turns)
            _require(all(type(info[k]) is int and info[k] >= 0 for k in _COUNTS))
            _require(info["selected"] <= budget and info["covered"] + info["pending"] == info["targets"])
            options.append({"budget": budget, **{k: info[k] for k in _COUNTS}})
        if options:
            _require(len(options) == len(_BUDGETS))
            rows.append({"decision": turns, "by_budget": options})
    return turns, rows


def review(raw):
    try:
        messages = holmes_io.history(raw)
        _require(messages and not messages[-1].get("tool_calls"))
        turns, rows = _freeze(messages)
        # Independently run the same completion, compaction, archive and call-ID
        # checks as the tool coach. No archived value can supply an earlier plan.
        checked = tool_coach_replay.review(raw)
        _require(checked["turns"] == turns)
        return {"turns": turns, "requests": checked["requests"], "rows": rows}
    except _INVALID:
        raise ValueError("invalid learning investigation") from None


def audit():
    files = trajectory_cost.sources(trajectory_cost.DEFAULT)
    _require(tuple(path.name for path in files) == trajectory_cost.FILES)
    checks = [{"run": path.stem, **review(holmes_io.read_response(path))} for path in files]
    rows = [row for check in checks for row in check["rows"]]
    # A target seen at two decisions counts twice. Coverage here is proposal
    # coverage only; no follow-up response is used to infer a recovered pair.
    totals = []
    for budget in _BUDGETS:
        entries = [row["by_budget"][budget] for row in rows]
        totals.append(
            {
                "budget": budget,
                "with_selection": sum(item["selected"] > 0 for item in entries),
                **{k: sum(item[k] for item in entries) for k in _COUNTS},
            }
        )
    summary = {
        "runs": len(checks),
        "turns": sum(check["turns"] for check in checks),
        "requests": sum(check["requests"] for check in checks),
        "with_plan": sum(bool(check["rows"]) for check in checks),
        "decisions": len(rows),
        "at_final": sum(row["decision"] == check["turns"] for check in checks for row in check["rows"]),
        "by_budget": totals,
    }
    return {"version": 1, "summary": summary, "checks": checks}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("choose a new output file")
    try:
        report = audit()
        encoded = json.dumps(report, allow_nan=False, indent=2) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as file:
            file.write(encoded)
    except (*_INVALID, OSError):
        parser.exit(2, "Cannot replay cart decisions or save the report.\n")
    print(json.dumps(report["summary"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
