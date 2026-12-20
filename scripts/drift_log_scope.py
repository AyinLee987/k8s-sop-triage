"""Match terminal log checks to independent archived page coordinates after localization."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import dispatch_comparison, drift_positions, redecision
from triage import (
    cart_claim,
    decision_drift,
    decision_format,
    decision_log_scope,
    holmes_io,
    log_coverage,
    tool_coach,
    trajectory,
    wording,
)
from triage.redecision import require


def _limited(message, field, span):
    report = cart_claim._report(message)
    target = report["not_causes"][int(field.split(".")[1])]
    why = target["why"]
    a, b = span
    target["why"] = why[:a] + "本次仅查阅已显示的日志片段，未展示部分待核实" + why[b:]
    text = message["content"]
    fence = holmes_io.json_fence(text)
    modified = json.dumps(report, ensure_ascii=False)
    if fence:
        require(fence.blocks == 1 and fence.multiline)
        modified = text[: fence.body_start] + modified + "\n" + text[fence.body_end :]
    variant = {"role": "assistant", "content": modified}
    require(holmes_io._same_json(cart_claim._report(variant), report))
    return variant


def _without(history, pages):
    # Delete the matched request/receipt pairs by identity. No other
    # observations are stitched into those slots. Numbers can shift.
    issued = {p["issued"]: req["id"] for p, req, _ in tool_coach._arrivals(history, latest_only=False)}
    keys = {issued[p["issued"]] for p in pages}
    out = []
    for row in history:
        if row["role"] == "tool" and row["tool_call_id"] in keys:
            continue
        if row["role"] == "assistant":
            kept = [req for req in row["tool_calls"] if req["id"] not in keys]
            if not kept:
                continue
            # The protocol requires contiguous ordinals within the edited batch.
            kept = [{**req, "index": i} if "index" in req else req for i, req in enumerate(kept)]
            row = {**row, "tool_calls": kept}
        out.append(row)
    return out


def _controls(history, message, note):
    def check(h, m):
        require(decision_drift.pending([*h, m], compacted=False) is not None)
        require(decision_format.inspect(m)["final"] == "complete")
        require(
            not any(
                r["field"] == note["field"] and r["kind"] == note["kind"]
                for r in decision_log_scope.review(h, m)
            )
        )

    check(history, _limited(message, note["field"], note["span"]))
    check(_without(history, note["pages"]), message)


def _numeric_controls(history, message, note):
    """Distinguish a necessary numeric page from an adjacent limited display."""
    hits = {hit["issued"] for hit in note["numeric"]}
    numeric = [page for page in note["pages"] if page["issued"] in hits]
    others = [page for page in note["pages"] if page["issued"] not in hits]
    require(len(hits) == len(numeric) > 0)
    if not others:
        return 0

    def remaining(mask):
        revised = _without(history, mask)
        step = decision_drift.pending([*revised, message], compacted=False)
        require(step is not None)
        return [
            r
            for r in step.get("exclusion_log_checks", [])
            if r["field"] == note["field"] and r["kind"] == note["kind"]
        ]

    require(not remaining(numeric))
    kept = remaining(others)
    require(len(kept) == 1 and kept[0].get("clauses") == note["clauses"])
    # Removing one page renumbers later calls. Compare visible fields, not ordinals.
    require([x["fields"] for x in kept[0]["numeric"]] == [x["fields"] for x in note["numeric"]])
    return 2


def audit(history, archive):
    decision_drift._prefix(history, False)
    require(not history[-1].get("tool_calls"))
    prefix = history[:-1]
    pending = {k: v for k, v in history[-1].items() if k != "token_count"}
    current = decision_log_scope.review(prefix, pending)
    counts = Counter(
        runs=1, readable=int(cart_claim._report(pending) is not None), localized=int(bool(current))
    )
    for note in current:
        counts[note["kind"]] += 1
        if note["kind"] == "partial_display":
            _controls(prefix, pending, note)
            counts["controls"] += 2
            if note.get("numeric"):
                counts["numeric_controls"] += _numeric_controls(prefix, pending, note)

    raw = {"messages": history, "tool_calls": archive, "result": pending["content"]}
    old = log_coverage.inspect(raw, trajectory.review(raw))
    baseline = (old or {}).get("items", [])
    if not baseline and not current:
        return counts, None
    require(old is not None)
    turns = old["report_turn"]
    slots, _ = drift_positions.positions(history, archive)
    by_slot = {slot: i for i, slot in enumerate(slots, 1)}
    require(len(by_slot) == len(archive))
    excluded = cart_claim._report(pending)["not_causes"]
    coords = {p["issued"]: p for p, _, _ in tool_coach._arrivals(prefix, latest_only=False)}
    original = {}
    for item in baseline:
        field = item["claim"] + "." + item["field"]
        claim = excluded[int(item["claim"].split(".")[1])]
        why = claim["why"]
        refs = []
        for page in item["pages"]:
            call = by_slot[page["call"]]
            pos = coords[call]
            require(pos["visible_from"] == page["visible_from"] <= turns)
            refs.append(
                {**pos, "archive": page["call"], "shown": page["shown"], "available": page["available"]}
            )
        original[field] = {
            "pages": refs,
            "service": item["service"],
            "isolated_phrase": bool(wording._LOG.search(why)),
            "also_denies_500": any(s in why for s in ("无 500", "无500", "没有 500", "没有500")),
        }
        counts["legacy_pages"] += len(refs)
    counts["legacy_runs"] += 1
    verified = set()
    for note in current:
        ref = original[note["field"]]
        require(note["turn"] == turns and ref["service"] == note["service"])
        for page in note["pages"]:
            page["archive"] = slots[page["issued"] - 1]
            verified.add(page["issued"])
            if note["kind"] == "partial_display":
                require({k: v for k, v in page.items() if k != "multiple_containers"} in ref["pages"])
                counts["matched_pages"] += 1
                counts["different_slot"] += int(page["issued"] != page["archive"])
    order, _ = dispatch_comparison._freeze(history, static_checks=True)
    verified.update(p["issued"] for entry in original.values() for p in entry["pages"])
    dispatch_comparison._check_originals(
        raw, history, {key: slots[i] for i, (key, _, _) in enumerate(order)}, order, sorted(verified)
    )
    return counts, {"turn": turns, "current": current, "baseline": original}


def collect():
    summary, records = Counter(), {}
    for label, h, a in redecision.histories():
        counts, result = audit(h, a)
        summary.update(counts)
        if result:
            records[label] = result
    return {"counts": dict(summary), "records": records}


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), allow_nan=False, sort_keys=True))
    except Exception:  # noqa: BLE001 - never reveal a private reason
        raise SystemExit("The terminal log checks could not be verified.") from None
