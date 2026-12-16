"""Replay per-decision tool advice, then independently map issued requests to the fixed FL archives."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import (
    grading_feedback,
    holmes_io,
    query_review,
    tool_coach,
    tool_localization,
)


def _require(ok):
    if not ok:
        raise ValueError("cannot align learning investigation")


def _freeze(messages):
    """The decision at i never receives message i, an archive mapping or a later outcome."""
    advice = []
    turns = 0
    for i, msg in enumerate(messages):
        if msg["role"] == "assistant":
            turns += 1
            for item in tool_coach.advise(messages[:i]):
                _require(item.summary["visible_from"] == turns)
                advice.append(item)
    return turns, tuple(advice)


def _requests(messages, saved):
    by_id = {entry["tool_call_id"]: i for i, entry in enumerate(saved, 1)}
    _require(len(by_id) == len(saved))
    issued, turn = [], 0
    for msg in messages:
        if msg["role"] != "assistant":
            continue
        turn += 1
        for req in msg.get("tool_calls") or ():
            call = by_id.pop(req["id"])
            fn = req["function"]
            _require(fn["name"] == saved[call - 1]["tool_name"])
            issued.append((call, turn, fn["name"], query_review._object(fn.get("arguments"))))
    _require(not by_id)
    return issued


def _review(raw):
    messages = holmes_io.history(raw)
    _require(messages and not messages[-1].get("tool_calls"))
    turns, frozen = _freeze(messages)

    # This second pass is retrospective. Keep disagreements instead of
    # filtering an earlier preview with information from the archive.
    _require(not grading_feedback.verified_assignment(raw))
    reference = tool_localization.locate(raw)
    if reference["state"] != "ready":
        reference = tool_localization.supplement(raw)
    _require(reference and reference["state"] in ("ready", "tool_only"))
    saved = raw.get("tool_calls", [])
    requests = _requests(messages, saved)
    hits = {hit["call"]: hit for hit in reference["hits"]}
    rows = []
    for item in sorted(frozen, key=lambda a: a.summary["issued"]):
        info = item.summary
        call, sent, name, _ = requests[info["issued"] - 1]
        _require(sent == info["turn"] and sent < info["visible_from"] <= turns)
        hit = hits.get(call, {})
        agrees = all(hit.get(k) == info[k] for k in ("code", "turn", "visible_from"))
        if agrees:
            del hits[call]
        same = []
        if item.params is not None:
            same = [
                number
                for number, turn, tool, params in requests
                if turn >= info["visible_from"] and tool == name and holmes_io._same_json(item.params, params)
            ]
        rows.append(
            {
                **info,
                "call": call,
                "at_final": info["visible_from"] == turns,
                "same_request": same,
                "also_localized": agrees,
                "advice": tool_coach.describe(item),
            }
        )
    _require(len({r["issued"] for r in rows}) == len(rows))
    # Simulate the positional join only to measure the resulting misalignment.
    return {
        "turns": turns,
        "requests": len(requests),
        "reordered": sum(i != n for i, (n, *_) in enumerate(requests, 1)),
        "wrong_tool": sum(tool != s["tool_name"] for (_, _, tool, _), s in zip(requests, saved, strict=True)),
        "wrong_turn": sum(turn != requests[n - 1][1] for n, turn, _, _ in requests),
        "reference": reference["state"],
        "reference_only": sorted(hits),
        "rows": rows,
    }


def review(raw):
    try:
        return _review(raw)
    except (ValueError, TypeError, IndexError, AttributeError, KeyError, RecursionError, OverflowError):
        raise ValueError("invalid investigation") from None


def audit():
    files = trajectory_cost.sources(trajectory_cost.DEFAULT)
    _require(tuple(p.name for p in files) == trajectory_cost.FILES)
    checks = [{"run": path.stem, **review(holmes_io.read_response(path))} for path in files]
    rows = [r for c in checks for r in c["rows"]]
    summary = {
        "runs": len(checks),
        **{
            key: sum(c[key] for c in checks)
            for key in ("turns", "requests", "reordered", "wrong_tool", "wrong_turn")
        },
        "with_advice": sum(bool(c["rows"]) for c in checks),
        "decisions": sum(len({r["visible_from"] for r in c["rows"]}) for c in checks),
        "suggestions": len(rows),
        "renumbered": sum(r["issued"] != r["call"] for r in rows),
        "at_final": sum(r["at_final"] for r in rows),
        "same_request": sum(bool(r["same_request"]) for r in rows),
        "also_localized": sum(r["also_localized"] for r in rows),
        "reference_only": sum(len(c["reference_only"]) for c in checks),
        "actions": dict(sorted(Counter(r["action"] for r in rows).items())),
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
        encoded = json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as file:
            file.write(encoded)
    except (ValueError, OSError, TypeError, KeyError, IndexError, RecursionError):
        parser.exit(2, "Cannot replay tool advice or save the report.\n")
    print(json.dumps(report["summary"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
