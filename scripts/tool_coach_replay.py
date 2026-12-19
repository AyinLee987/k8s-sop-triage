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
    table_literals,
    tool_coach,
    tool_localization,
)
from triage import (
    query_arguments as argument_review,
)


def _require(ok):
    if not ok:
        raise ValueError("cannot align learning investigation")


def _freeze(messages, *, query_arguments=False, table_filters=False):
    """The decision at i never receives message i, an archive mapping or a later outcome."""
    advice = []
    advise = tool_coach.advise_query_arguments if query_arguments else tool_coach.advise
    if table_filters:
        advise = tool_coach.advise_table_filters
    turns = 0
    for i, msg in enumerate(messages):
        if msg["role"] == "assistant":
            turns += 1
            for item in advise(messages[:i]):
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
            call = by_id.pop(req["id"], None)
            _require(call is not None)
            fn = req["function"]
            _require(fn["name"] == saved[call - 1]["tool_name"])
            issued.append((call, turn, fn["name"], query_review._object(fn.get("arguments"))))
    _require(not by_id)
    return issued


def _first_visible(rows, baseline):
    if not rows:
        return "none"
    if not baseline:
        return "new"
    current = min(r["visible_from"] for r in rows)
    previous = min(r["visible_from"] for r in baseline)
    if current == previous:
        return "same"
    return "earlier" if current < previous else "later"


def _arguments(raw, frozen, requests, turns, baseline):
    """Keep the online decision even when an archive cannot corroborate it."""
    reference = argument_review.inspect(raw)
    hits = {row["call"]: row for row in reference["rows"]}
    rows = []
    for item in sorted(frozen, key=lambda a: a.summary["issued"]):
        info = item.summary
        call, sent, name, _ = requests[info["issued"] - 1]
        _require(sent == info["turn"] and sent < info["visible_from"] <= turns)
        _require(query_review.TOOLS[name] == info["kind"])
        hit = hits.get(call, {})
        agrees = None
        if reference["state"] == "ready":
            agrees = all(hit.get(k) == info[k] for k in ("kind", "field", "turn", "visible_from"))
            if agrees:
                del hits[call]
        rows.append(
            {
                **info,
                "call": call,
                "at_final": info["visible_from"] == turns,
                "already_calls": [requests[n - 1][0] for n in info["already_issued"]],
                "also_localized": agrees,
                "advice": tool_coach.describe(item),
            }
        )
    return {
        "reference": reference["state"],
        "reference_only": sorted(hits),
        "rows": rows,
        "first_vs_v1": _first_visible(rows, baseline),
    }


def _filters(raw, frozen, requests, result):
    """Compare frozen warnings to the complete audit without backdating a later discovery."""
    available = result["reference"] == "ready"
    archive = table_literals.inspect(raw) if available else None
    hits = {r["call"]: r for r in (archive or {}).get("rows", []) if r["category"] == "empty"}
    rows = []
    for item in sorted(frozen, key=lambda a: a.summary["issued"]):
        info = item.summary
        call, sent, name, _ = requests[info["issued"] - 1]
        _require(sent == info["turn"] and sent < info["visible_from"] <= result["turns"])
        _require(query_review.TOOLS[name] == "table")
        agrees = None
        if available:
            hit = hits.get(call, {})
            agrees = (
                hit.get("turn") == sent
                and hit.get("visible_from") == info["visible_from"]
                and ("label_selector" in hit["literal"]) == info["literal_label"]
            )
            if agrees:
                del hits[call]
        rows.append(
            {
                **info,
                "call": call,
                "at_final": info["visible_from"] == result["turns"],
                "also_localized": agrees,
                "advice": tool_coach.describe(item),
            }
        )
    baseline = [r for r in result["rows"] if not r.get("local_only")] + result["query_arguments"]["rows"]
    earlier = min((r["visible_from"] for r in baseline), default=None)
    first = min((r["visible_from"] for r in rows), default=None)
    return {
        "reference": result["reference"],
        "reference_only": sorted(hits),
        "rows": rows,
        "first_vs_v2": _first_visible(rows, baseline),
        "lead_turns": earlier - first if earlier and first and earlier > first else 0,
        "new_decisions": len({r["visible_from"] for r in rows} - {r["visible_from"] for r in baseline}),
    }


def _review(raw, *, query_arguments=False, table_filters=False, feedback_only=False):
    _require(type(feedback_only) is bool)
    messages = holmes_io.history(raw)
    _require(messages and not messages[-1].get("tool_calls"))
    turns, frozen = _freeze(messages)
    if table_filters:
        query_arguments = True
        _, filters = _freeze(messages, table_filters=True)
    if query_arguments:
        _, arguments = _freeze(messages, query_arguments=True)

    # This second pass is retrospective. Keep disagreements instead of
    # filtering an earlier preview with information from the archive.
    _require(not grading_feedback.verified_assignment(raw))
    reference = tool_localization.locate(raw)
    if reference["state"] != "ready":
        reference = tool_localization.supplement(raw)
    _require(reference and reference["state"] in ("ready", "tool_only"))
    saved = raw.get("tool_calls", [])
    requests = _requests(messages, saved)
    # The two historical serializers never emitted a hint for omitted
    # jq selectors. Exclude those local checks from both sides of a replay.
    local = {n for n, _, name, args in requests if tool_coach._compact_service(name, args)}
    hits = {
        hit["call"]: hit for hit in reference["hits"] if not (feedback_only and hit["call"] in local)
    }
    rows = []
    for item in sorted(frozen, key=lambda a: a.summary["issued"]):
        info = item.summary
        call, sent, name, _ = requests[info["issued"] - 1]
        _require(sent == info["turn"] and sent < info["visible_from"] <= turns)
        if call in local and feedback_only:
            continue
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
        if call in local:
            rows[-1]["local_only"] = True
    _require(len({r["issued"] for r in rows}) == len(rows))
    # Simulate the positional join only to measure the resulting misalignment.
    result = {
        "turns": turns,
        "requests": len(requests),
        "reordered": sum(i != n for i, (n, *_) in enumerate(requests, 1)),
        "wrong_tool": sum(tool != s["tool_name"] for (_, _, tool, _), s in zip(requests, saved, strict=True)),
        "wrong_turn": sum(turn != requests[n - 1][1] for n, turn, _, _ in requests),
        "reference": reference["state"],
        "reference_only": sorted(hits),
        "rows": rows,
    }

    if query_arguments:
        v1 = [r for r in rows if not r.get("local_only")]
        result["query_arguments"] = _arguments(raw, arguments, requests, turns, v1)
    if table_filters:
        result["table_filters"] = _filters(raw, filters, requests, result)
    return result


def review(raw, *, query_arguments=False, table_filters=False, feedback_only=False):
    """Exclude local-only checks for comparisons against the two pinned serializers."""
    try:
        return _review(raw, query_arguments=query_arguments, table_filters=table_filters, feedback_only=feedback_only)
    except (ValueError, TypeError, IndexError, AttributeError, KeyError, RecursionError, OverflowError):
        raise ValueError("invalid investigation") from None


def _advice_totals(checks, key, comparison):
    reports = [c[key] for c in checks]
    rows = [row for report in reports for row in report["rows"]]
    return {
        "suggestions": len(rows),
        "with_advice": sum(bool(r["rows"]) for r in reports),
        "decisions": sum(len({row["visible_from"] for row in r["rows"]}) for r in reports),
        "actions": dict(sorted(Counter(row["action"] for row in rows).items())),
        comparison: dict(sorted(Counter(r[comparison] for r in reports).items())),
        "reference": dict(sorted(Counter(r["reference"] for r in reports).items())),
        "also_localized": sum(row["also_localized"] is True for row in rows),
        "unmatched": sum(row["also_localized"] is False for row in rows),
        "unverified": sum(row["also_localized"] is None for row in rows),
        "reference_only": sum(len(r["reference_only"]) for r in reports),
    }


def audit(*, query_arguments=False, table_filters=False):
    files = trajectory_cost.sources(trajectory_cost.DEFAULT)
    _require(tuple(p.name for p in files) == trajectory_cost.FILES)
    checks = [
        {
            "run": path.stem,
            **review(
                holmes_io.read_response(path), query_arguments=query_arguments, table_filters=table_filters
            ),
        }
        for path in files
    ]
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
    if query_arguments or table_filters:
        summary["query_arguments"] = _advice_totals(checks, "query_arguments", "first_vs_v1")
    if table_filters:
        summary["table_filters"] = {
            **_advice_totals(checks, "table_filters", "first_vs_v2"),
            "new_decisions": sum(c["table_filters"]["new_decisions"] for c in checks),
        }
    return {"version": 1, "summary": summary, "checks": checks}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--query-arguments", action="store_true", help="also replay unquoted query arguments")
    parser.add_argument(
        "--table-filters",
        action="store_true",
        help="check empty literal filters alongside both earlier detectors",
    )
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("choose a new output file")
    try:
        if args.table_filters:
            report = audit(table_filters=True)
        else:
            report = audit(query_arguments=True) if args.query_arguments else audit()
        encoded = json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as file:
            file.write(encoded)
    except (ValueError, OSError, TypeError, KeyError, IndexError, RecursionError):
        parser.exit(2, "Cannot replay tool advice or save the report.\n")
    print(json.dumps(report["summary"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
