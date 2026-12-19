"""Follow-up actions after log count discrepancies. Aggregate only, no tool execution."""

from __future__ import annotations

import json
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import drift_log_limit_replay, redecision, tool_coach_replay
from triage import (
    decision_log_limits,
    drift_log_followup,
    drift_prompt,
    holmes_io,
    log_stages,
    query_review,
    tool_coach,
)
from triage.redecision import require

# A descriptive partition by closest available match. A larger request
# need not have been a good choice or have returned the original log.
_ORDER = (
    "larger_enough",
    "larger_short",
    "repeat",
    "smaller",
    "no_limit",
    "default_only",
    "changed_filter",
    "changed_window",
    "same_name_unknown",
    "other_log",
    "unknown_log",
)


@dataclass(frozen=True, repr=False)
class Read:
    issued: int
    turn: int
    args: dict | None
    counts: dict | None


def _inventory(rows):
    turn, numbers = drift_prompt._checked_history(rows)
    reads = {}
    for pos, req, reply in tool_coach._arrivals(rows, latest_only=False):
        require(numbers[req["id"]] == pos["issued"] and pos["turn"] + 1 == pos["visible_from"])
        fn = req["function"]
        if fn["name"] == "fetch_pod_logs":
            n = pos["issued"]
            reads[n] = Read(
                n,
                pos["turn"],
                query_review._object(fn["arguments"]),
                decision_log_limits._page_counts(req, reply),
            )
    return turn, reads


def _narrow(p):
    c = p.counts
    return bool(c and c["shown"] < c["available"] < c["matched"])


def _crosses(p):
    return p.counts["available"] <= 100 < p.counts["matched"]


def _classify(page, after):
    a, b = page.args, after.args
    if not b or not all(type(b.get(k)) is str and b[k] for k in ("pod_name", "namespace")):
        return "unknown_log"
    if a["pod_name"] != b["pod_name"] or a["namespace"] != b["namespace"]:
        return "other_log"
    if not log_stages._request_fields({"exclude_filter": None, **b}):
        return "same_name_unknown"
    changes = set(drift_log_followup._changed(a, b))
    if changes & {"start_time", "end_time"}:
        return "changed_window"
    if changes - {"limit"}:
        if (
            changes - {"limit"} == {"exclude_filter"}
            and a.get("exclude_filter") is b.get("exclude_filter") is None
        ):
            return "default_only"
        return "changed_filter"
    if b["limit"] is None:
        return "no_limit"
    if b["limit"] <= a["limit"]:
        return "repeat" if b["limit"] == a["limit"] else "smaller"
    return "larger_enough" if b["limit"] >= page.counts["available"] else "larger_short"


def _matching_columns(p, q):
    if p.turn != q.turn or not q.counts:
        return False
    return p.args["filter"] != q.args["filter"] and all(
        p.args[k] == q.args[k] for k in ("namespace", "pod_name", "start_time", "end_time")
    )


def _track(pages, reads, turn, *, immediate):
    matches = Counter()
    later, larger, paired, original_turns = set(), set(), set(), set()
    for p in pages:
        original_turns.add(p.turn)
        seen = set()
        for q in reads.values():
            if q.turn <= p.turn or (immediate and q.turn != p.turn + 1):
                continue
            later.add(q.issued)
            kind = _classify(p, q)
            seen.add(kind)
            if kind not in ("unknown_log", "other_log"):
                paired.add(q.issued)
            if kind.startswith("larger_"):
                larger.add(q.issued)
                if q.counts is None:
                    seen.add("later_page_unverified")
                elif q.counts["shown"] == q.counts["available"]:
                    seen.add("later_page_full")
                else:
                    seen.add("later_page_partial")
        if seen:
            best = next(k for k in _ORDER if k in seen)
        else:
            best = "next_answer" if p.turn == turn else "no_log"
        matches["closest_" + best] += 1
        matches["with_same_name"] += int(bool(seen - {"other_log", "unknown_log"}))
        matches["with_larger"] += int(bool(seen & {"larger_enough", "larger_short"}))
        matches.update("any_" + k for k in seen)
    matches.update(
        pages=len(pages),
        source_batches=len(original_turns),
        log_calls=len(later),
        same_name_calls=len(paired),
        larger_calls=len(larger),
    )
    return matches


def _columns(pages, reads):
    pairs, expanded = set(), set()
    summary = Counter()
    for p in pages:
        others = [q for q in reads.values() if _matching_columns(p, q)]
        kept = [q for q in others if _narrow(q)]
        for q in others:
            pair = tuple(sorted((p.issued, q.issued)))
            expanded.add(pair)
            if _narrow(q):
                pairs.add(pair)
        summary["with_strict_peer"] += bool(kept)
        summary["with_any_peer"] += bool(others)
        summary["gained_peer"] += bool(others and not kept)
        summary["has_equal_peer"] += any(q.counts["matched"] == q.counts["available"] for q in others)
        summary["has_full_peer"] += any(q.counts["shown"] == q.counts["available"] for q in others)
    summary.update(pages=len(pages), strict_pairs=len(pairs), possible_pairs=len(expanded))
    return summary


def _summary(turn, reads):
    pages = [p for p in reads.values() if _narrow(p)]
    crossing = [p for p in pages if _crosses(p)]
    report = {"columns": _columns(pages, reads)}
    for name, subset in (("all", pages), ("at_100", crossing)):
        for when in ("next", "later_inclusive"):
            report[name + "_" + when] = _track(subset, reads, turn, immediate=when == "next")
    return report


def _reverse(rows):
    copy = list(rows)
    for i, m in enumerate(rows):
        if m["role"] == "assistant":
            n = len(m["tool_calls"])
            copy[i + 1 : i + 1 + n] = reversed(rows[i + 1 : i + 1 + n])
    return copy


def audit(history, archive):
    require(history[-1]["role"] == "assistant" and not history[-1].get("tool_calls"))
    rows = history[:-1]
    turn, reads = _inventory(rows)
    expected = drift_log_limit_replay._expected(history, archive)
    original = [
        {
            "issued": p.issued,
            "turn": p.turn,
            "visible_from": p.turn + 1,
            **p.counts,
            "omitted": p.counts["available"] - p.counts["shown"],
        }
        for p in sorted(reads.values(), key=lambda x: x.issued)
        if _narrow(p)
    ]
    require(holmes_io._same_json(original, expected))
    requests = tool_coach_replay._requests(history, archive)
    require(set(reads) == {i for i, (_, _, tool, _) in enumerate(requests, 1) if tool == "fetch_pod_logs"})
    for n, p in reads.items():
        _, t, _, args = requests[n - 1]
        require(p.turn == t and holmes_io._same_json(p.args, args))
    report = _summary(turn, reads)
    if original:
        require(report == _summary(*_inventory(_reverse(rows))))
    return report, turn, len(requests)


def run():
    totals = Counter()
    groups = {}
    for _, h, archive in redecision.histories():
        report, turn, n = audit(h, archive)
        totals.update(
            runs=1,
            batches=turn,
            requests=n,
            with_pages=int(bool(report["columns"]["pages"])),
            with_crossing=int(bool(report["at_100_next"]["pages"])),
        )
        for name, data in report.items():
            groups.setdefault(name, Counter()).update(data)
    require(totals == Counter(runs=24, batches=451, requests=898, with_pages=4, with_crossing=3))
    require(groups["all_next"]["pages"] == 14 and groups["at_100_next"]["pages"] == 5)
    return {"totals": totals, **groups}


if __name__ == "__main__":
    try:
        print(json.dumps(run(), sort_keys=True))
    except Exception:  # noqa: BLE001 - no archive contents or identifiers
        raise SystemExit("Could not verify log follow-ups.") from None
