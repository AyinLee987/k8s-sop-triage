"""Mask follow-up receipts for a fixed submission. Never rerun or infer the author's decision."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import drift_answer_evidence, drift_followup, redecision
from triage import decision_drift, holmes_io, tool_coach
from triage.redecision import require


def _snapshot(messages):
    """Bind checks by claim position, not by a possibly replaceable source."""
    step = decision_drift.pending(messages, compacted=False)
    require(step is not None and not messages[-1].get("tool_calls"))
    found = {}

    def include(channel, row, detail, pages, related=()):
        key = (
            channel,
            row["kind"],
            detail.get("field"),
            detail.get("line"),
            tuple(detail.get("span", ())),
            detail.get("service"),
            detail.get("measure"),
        )
        require(key not in found and row["turn"] == step["turn"])
        found[key] = (row, sorted(pages), sorted(related))

    for row in step["events"]:
        require(row["issued"] is None)
        if row["kind"] == "scope_conflict":
            row = {**row, "evidence": step["answer_evidence"]}
        include("event", row, row, row["prior"])
    if row := step.get("terminal"):
        detail = row.get("check", {})
        if row["kind"] == "check_shipper_count":
            include(
                "terminal", row, detail, [detail["page"]["issued"]], [p["issued"] for p in detail["overlaps"]]
            )
        else:
            include("terminal", row, detail, row.get("prior", ()))
    for row in step.get("exclusion_log_checks", ()):
        include("exclusion", row, row, [p["issued"] for p in row["pages"]])
    return found


def _label(key):
    channel, kind, field, line, span, _, _ = key
    return {"channel": channel, "kind": kind, "field": field, "line": line, "span": list(span)}


def _difference(before, after, key):
    if key not in before:
        return "added" if key in after else "neither"
    if key not in after:
        return "absent"
    a, b = before[key], after[key]
    if holmes_io._same_json(a[0], b[0]):
        return "same"
    if a[1] != b[1]:
        return "new_source"
    return "other_overlap" if a[2] != b[2] else "changed"


def _prefixes(history, masked, keys):
    """Earliest support for a *fixed* question, distinct from its submission."""
    found = {k: {"original": None, "without": None} for k in keys}
    turn = 0
    for index, msg in enumerate(history):
        if msg["role"] != "assistant":
            continue
        turn += 1
        for tag, records in (("original", history), ("without", masked)):
            if all(ref[tag] is not None for ref in found.values()):
                continue
            supported = _snapshot([*records[:index], records[-1]])
            for k, ref in found.items():
                if k in supported and ref[tag] is None:
                    ref[tag] = {"turn": turn, "pages": supported[k][1]}
    return found


def compare(history, group, control, *, baseline=None):
    """Keep the submission fixed while changing only visible tool bodies."""
    baseline = _snapshot(history) if baseline is None else baseline
    ids = {p["issued"]: req["id"] for p, req, _ in tool_coach._arrivals(history, latest_only=False)}
    numbers = set(ids)
    issued = {cid: n for n, cid in ids.items()}
    hidden = set(group)
    require(bool(hidden) and len(group) == len(hidden) and hidden <= numbers)
    require(
        control is None
        or (len(set(control)) == len(control) == len(group) and set(control) <= numbers - hidden)
    )

    def mask(blocked):
        return drift_answer_evidence._without(history, issued, blocked)

    masked = mask(hidden)
    removed = _snapshot(masked)
    only = _snapshot(mask(numbers - hidden))
    placebo = _snapshot(mask(set(control))) if control is not None else None
    keys = set(baseline) | set(removed) | set(only) | set(placebo or {})
    changed = [k for k in keys if _difference(baseline, removed, k) not in ("same", "neither")]
    when = _prefixes(history, masked, changed) if changed else {}
    singles = {}
    if changed:
        for n in sorted(hidden):
            singles[n] = (_snapshot(mask({n})), _snapshot(mask(numbers - {n})))

    effects = []
    for k in sorted(keys, key=str):

        def outcome(result, key=k):
            if result is None:
                return None
            return _difference(baseline, result, key)

        row = {
            **_label(k),
            "sources": baseline[k][1] if k in baseline else [],
            "overlaps": baseline[k][2] if k in baseline else [],
            "without": outcome(removed),
            "only": outcome(only),
            "control": outcome(placebo),
        }
        if k in when:
            row["first_support"] = when[k]
            row["pages"] = [
                {"issued": n, "without": outcome(drop), "only": outcome(keep)}
                for n, (drop, keep) in singles.items()
            ]
        effects.append(row)
    return {"group": sorted(hidden), "control": control, "effects": effects}


def _controls(reads, source, group, cited):
    # Use nearby nonempty pages outside the broad target, avoiding all original
    # citations. Keep the same tool where possible. This is a limited negative control.
    candidates = [
        n for n, r in reads.items() if r.state == "nonempty" and n not in cited and not source.same_target(r)
    ]
    if len(candidates) < len(group):
        return None

    def rank(n):
        return reads[n].name != source.name, min(abs(n - i) for i in group), n

    return sorted(sorted(candidates, key=rank)[: len(group)])


def audit(history, archive):
    record = drift_followup.inspect(history)
    baseline = _snapshot(history)
    checked = {n for _, pages, related in baseline.values() for n in pages + related}
    reads = {
        p["issued"]: r
        for p, req, reply in tool_coach._arrivals(history, latest_only=False)
        if (r := drift_followup._read(p, req, reply))
    }
    tasks = []
    controls = set()
    for row in record["rows"]:
        n = row["issued"]
        if n is None:
            continue
        group = [p["issued"] for p in row["peers"] if p["phase"] == "later" and p["state"] == "nonempty"]
        control = _controls(reads, reads[n], group, checked) if group else None
        controls.update(control or ())
        tasks.append((n, row["kind"], group, control))
    drift_followup.bind(history, archive, record, checked | controls)
    results = []
    for n, kind, group, control in tasks:
        row = {"issued": n, "kind": kind, "group": group}
        if group:
            row.update(compare(history, group, control, baseline=baseline))
        results.append(row)
    return {"submitted": record["submitted"], "checks": len(baseline), "trials": results}


def collect():
    counts, records = Counter(), {}
    for label, history, archive in redecision.histories():
        record = audit(history, archive)
        records[label] = record
        counts.update(investigations=1, checks=record["checks"], tools=len(record["trials"]))
        for t in record["trials"]:
            if not t["group"]:
                counts["no_group"] += 1
                continue
            counts["groups"] += 1
            counts["matched_control"] += int(t["control"] is not None)
            for mode in ("without", "only", "control"):
                counts[mode + "_changed"] += int(
                    any(r[mode] not in ("same", "neither", None) for r in t["effects"])
                )
            counts["groups_with_checks"] += int(bool(record["checks"]))
    return {"counts": dict(counts), "records": records}


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), allow_nan=False, sort_keys=True))
    except Exception:  # noqa: BLE001 - private archive
        raise SystemExit("Could not verify the controlled comparison.") from None
