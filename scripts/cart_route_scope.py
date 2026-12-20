"""Audit only the visible GET /cart 500s at the first single-Service decision.

Read the pinned learning histories, never an evaluation bank or a supplied path.
Only aggregate counts leave the process. No request or reply is replayed live.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import incident_drift, redecision
from triage import (
    cart_gap_coach,
    cart_request_review,
    cart_retrospective,
    cart_service_assist,
    cart_service_path,
    holmes_io,
    tool_coach,
    trajectory,
)
from triage.redecision import require


def _scope(history, route, turn):
    view = cart_request_review.review(history)
    gaps = cart_request_review.gaps(history)
    require(view and gaps is not None and route.state == "selected")
    require(turn == 1 + sum(m["role"] == "assistant" for m in history))
    requests = [r for r in view["requests"] if r["http"] == 500]
    pages = {r["issued"] for row in requests for r in row["references"]}
    batch = {pos["issued"] for pos, _, _ in tool_coach._arrivals(history)}
    source = {w.issued for w in route.witnesses}
    require(source and source <= batch and source <= pages)
    counts = Counter(source_pages=len(source))
    for scope, ids in (("source", source), ("batch", batch), ("prefix", pages)):
        matched = set()
        new, old, missing = 0, 0, 0
        for row in requests:
            refs = row["references"]
            if not any(r["issued"] in ids for r in refs):
                continue
            # Restrict membership by page, never discard earlier evidence for the same request.
            first = next((r for r in refs if r.get("rpc")), None)
            if not first:
                missing += 1
            elif first["turn"] == turn - 1:
                new += 1
                matched.add((first["issued"], first["error_line"], first["completion_line"]))
            else:
                require(first["turn"] < turn - 1)
                old += 1
        require(missing == sum(any(r["issued"] in ids for r in g["completions"]) for g in gaps))
        if scope == "source":
            require(new == len(route.witnesses))
            require(matched == {(w.issued, w.error_line, w.completion_line) for w in route.witnesses})
        counts.update({scope + "_new": new, scope + "_earlier": old, scope + "_missing": missing})
    return counts, pages


def _first_seen(prefix, note):
    # An earlier ordinary page may already have shown the unpaired completion.
    ref_to_first = {
        (r["issued"], r["completion_line"]): g["completions"][0]
        for g in cart_request_review.gaps(prefix)
        if g["state"] == "no_visible_error"
        for r in g["completions"]
    }
    first = []
    for refs in note["requests"]:
        starts = [ref_to_first[r["issued"], r["completion_line"]] for r in refs]
        require(all(s is starts[0] for s in starts))
        first.append(starts[0])
    return first


def _timing(history, notes, seen, found, required):
    """Order the first *advice* per request, independently of the server timestamp."""
    pages = {
        pos["issued"]: cart_request_review._page(req, reply)
        for pos, req, reply in tool_coach._arrivals(history, latest_only=False)
        if pos["issued"] in required
    }
    require(pages.keys() == required and all(pages.values()))
    targets = cart_retrospective._origin(pages, notes)
    first_seen = cart_retrospective._origin(pages, seen)
    require(first_seen.keys() == targets.keys())
    selected = set()
    if found:
        turn, choice, _ = found
        for witness in choice.witnesses:
            args, _, text, _ = pages[witness.issued]
            selected.add(cart_retrospective._identity(args, text, witness.completion_line))
        require(len(selected) == len(choice.witnesses))

    def timing(decision):
        if not found:
            return "no_selection"
        if decision < turn:
            return "before"
        return "same" if decision == turn else "after"

    counts = Counter(gap_targets=len(targets), selected_targets_in_gaps=len(selected.intersection(targets)))
    for name, rows in (("decisions", notes), ("targets", targets.values())):
        counts.update("gap_" + name + "_" + timing(row["decision"]) for row in rows)
    for key, item in first_seen.items():
        require(item["decision"] <= targets[key]["decision"])
        counts["first_seen_" + timing(item["decision"])] += 1
        counts["seen_before_advice"] += int(item["decision"] < targets[key]["decision"])
    return counts


def audit(raw):
    h = holmes_io.evidence_history(raw)
    counts = Counter(investigations=1)
    found = None
    alerted = set()
    notes = []
    seen = []
    for turn, cut in enumerate([i for i, m in enumerate(h) if m["role"] == "assistant"], 1):
        prefix = h[:cut]
        if not prefix or prefix[-1]["role"] != "tool":
            continue
        counts["batches"] += 1
        if found is None:
            choice = cart_service_assist.select(prefix)
            if choice.state == "selected":
                scope, pages = _scope(prefix, choice, turn)
                found = turn, choice, pages
                counts.update(scope)
                counts["selected"] += 1
        if gap := cart_gap_coach.advise(prefix):
            require(gap["decision"] == turn)
            notes.append(gap)
            for r in _first_seen(prefix, gap):
                alerted.add(r["issued"])
                seen.append({"decision": r["visible_from"], "requests": [[r]]})
            counts["gap_decisions"] += 1
            alerted.update(r["issued"] for r in gap["sources"])
    # Only after freezing the first decision, map it to the archive and local report.
    note = cart_service_path.inspect(raw, trajectory.review(raw))
    require(bool(note) == bool(found))
    counts["with_gaps"] = int(bool(alerted))
    counts["both"] = int(bool(found and alerted))
    required = alerted.union(found[2] if found else ())
    if required:
        slots = incident_drift._receipts(h, raw["tool_calls"], required)
        counts.update(_timing(h, notes, seen, found, required))
    if found:
        turn, choice, _ = found
        require(
            note["decision"] == turn
            and note["sources"]
            == [
                {"call": slots[w.issued], "error_line": w.error_line, "completion_line": w.completion_line}
                for w in choice.witnesses
            ]
        )
    return counts


def collect():
    totals = Counter()
    for _, raw in redecision._records():
        totals.update(audit(raw))
    require(totals["investigations"] == 24 and totals["batches"] == 451)
    return dict(totals)


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), sort_keys=True))
    except Exception:  # noqa: BLE001 - never print archived payloads on malformed input
        raise SystemExit("Could not validate the cart evidence boundaries.") from None
