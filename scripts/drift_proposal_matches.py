"""Compare actual later choices with local proposals from each original prefix.

Offline only. No argument, private identifier, receipt text or expression is emitted.
A match says nothing about acceptance, execution or the author's intent.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict

from scripts import redecision
from triage import (
    decision_drift,
    dispatch_review,
    drift_guidance,
    drift_repair,
    drift_revision,
    holmes_io,
    query_review,
)
from triage.redecision import require


def _same(fn, other):
    if fn["name"] != other["name"]:
        return False
    left = query_review._object(fn["arguments"])
    right = query_review._object(other["arguments"])
    return left is not None and right is not None and holmes_io._same_json(left, right)


def _available(prefix):
    """Check this batch before assessing any later choice. Never continue an edited history."""
    source = drift_repair._Batch(prefix)
    available = {}
    facts = drift_repair._inspect(source, candidates=available)
    calls = prefix[-1]["tool_calls"]
    proposals = {}
    for row in facts["actions"]:
        label, n, pos = row["check"], row["issued"], row["position"]
        offers = {}
        if label == "shared_revision_query":
            offer = proposals[row["same_as_issued"]]["confirm_revision_query"]
            offers["confirm_revision_query"] = offer
        elif n in available:
            choice = available[n]
            if label == "confirm_revision_query":
                offer = {
                    "name": choice.summary()["tool"],
                    "arguments": json.dumps(choice.params, allow_nan=False),
                }
            else:
                offer = choice.history[-1]["tool_calls"][pos - 1]["function"]
            offers[label] = offer
        if row["kind"] == "metadata_path":
            table = drift_repair.preview_revision_table(prefix, compacted=False, issued=n)
            if table.replacement:
                offers[table.state] = table.replacement
        for key, fn in offers.items():
            checked = drift_revision._compare(source, issued=n, replacement=fn)
            require(checked["state"] == "compared" and checked["position"] == pos)
            require(checked["before"] == [row["kind"]] and not checked["after"])
            require(not checked["changes"] and not checked["peers_changed"])
            require(not _same(calls[pos - 1]["function"], fn))
            if key in ("confirm_revision_table", "review_row_filter"):
                require(checked.get("column_edit") == "escape_revision")
                require(checked["confirm"] == (["row_filter"] if key == "review_row_filter" else []))
            else:
                require(checked["confirm"] == drift_guidance._CONFIRM[key])
                require(checked["tool_changed"] == (key == "confirm_revision_query"))
                if key == "address":
                    require(checked.get("verified_edit") == "drop_ip")
        proposals[n] = offers
    return facts, proposals


def _observe(source, calls, offers):
    turn, n = source["turn"], source["issued"]
    original = calls[n][1]
    later = {k: fn for k, (t, fn) in calls.items() if t > turn}
    row = {
        **source,
        "opportunity": bool(later),
        "same_tool": any(fn["name"] == original["name"] for fn in later.values()),
        "raw_resend": any(
            fn["name"] == original["name"] and fn["arguments"] == original["arguments"]
            for fn in later.values()
        ),
        "options": [],
    }
    for kind, proposed in offers.items():
        prior = []
        same_batch = []
        matches = []
        for k, (t, fn) in calls.items():
            if _same(fn, proposed):
                if t < turn:
                    prior.append(k)
                elif t == turn:
                    same_batch.append(k)
                else:
                    matches.append({"turn": t, "issued": k})
        row["options"].append({"check": kind, "prior": prior, "parallel": same_batch, "later": matches})
    return row


def _pages(rows, report):
    """Attach at most the verified log evidence from the existing single-page check."""
    observed = {e["issued"]: e["followup"] for e in report["errors"] if "followup" in e}
    for row in rows:
        proof = observed.get(row["issued"])
        if not proof or proof["fields"] != ["logs"] or proof["state"] != "full":
            continue
        witnesses = {p["issued"]: p for p in proof["pages"]}
        for opt in row["options"]:
            for hit in opt["later"]:
                if page := witnesses.get(hit["issued"]):
                    require(row["turn"] < hit["turn"] < proof["visible_from"] <= report["turns"])
                    hit["log_page"] = {
                        "visible_from": proof["visible_from"],
                        "shown": page["shown"],
                        "available": page["available"],
                    }


def inspect(history, *, compacted):
    """Inspect one through-draft history. No claim that an unmatched proposal is necessary."""
    try:
        require(compacted is False and type(history) is list)
        calls = {}
        pending = []
        turn = 0
        for i, message in enumerate(history):
            if message.get("role") != "assistant":
                continue
            turn += 1
            batch = message.get("tool_calls")
            if not batch:
                require(i == len(history) - 1)
                break
            facts, proposals = _available(history[: i + 1])
            require(facts["turn"] == turn)
            start = len(calls)
            for req in batch:
                calls[len(calls) + 1] = (turn, req["function"])
            for row in facts["actions"]:
                require(start + row["position"] == row["issued"])
                origin = {k: row[k] for k in ("issued", "kind")}
                pending.append(({"turn": turn, **origin}, proposals[row["issued"]]))
        # Only now use the full report, as an independent check of draft positions
        # and to include any receipt-confirmed ties in the denominators.
        report = decision_drift.locate(history, compacted=compacted)
        require(report and report["turns"] == turn)
        verified = [r for r in decision_drift.verified_actions(report) if r["issued"] is not None]
        drafts = [
            {k: r[k] for k in ("turn", "issued", "kind")} for r in verified if r["verified_by"] == "draft"
        ]
        require([r for r, _ in pending] == drafts)
        first = {r["issued"] for r in decision_drift.first_verified(report) if r["issued"] is not None}
        rows = [_observe({**r, "first": r["issued"] in first}, calls, opts) for r, opts in pending]
        _pages(rows, report)
        return {
            "batches": turn - int(report["last"] == "answer"),
            "calls": len(calls),
            "verified": len(verified),
            "first": len(first),
            "rows": rows,
        }
    except dispatch_review._INVALID:
        return None


def counts(record, *, first):
    rows = [r for r in record["rows"] if not first or r["first"]]
    total = Counter(origins=record["first" if first else "verified"], drafts=len(rows))
    total["reply_only"] = total["origins"] - len(rows)
    matching = defaultdict(set)
    next_hits = set()
    for row in record["rows"]:
        for item in row["options"]:
            for later in item["later"]:
                matching[later["issued"]].add(row["issued"])
    selected = set()
    for row in rows:
        if not row["options"]:
            continue
        total["with_proposal"] += 1
        for key in ("opportunity", "same_tool", "raw_resend"):
            total[key] += int(row[key])
        all_hits = set()
        exclusive = set()
        for opt in row["options"]:
            total["options"] += 1
            key = opt["check"]
            total["offered_" + key] += 1
            total["prior"] += int(bool(opt["prior"]))
            total["parallel"] += int(bool(opt["parallel"]))
            if opt["later"]:
                total["matched_" + key] += 1
            for hit in opt["later"]:
                k = hit["issued"]
                selected.add(k)
                all_hits.add(k)
                if not opt["prior"] and not opt["parallel"] and len(matching[k]) == 1:
                    exclusive.add(k)
                    if hit["turn"] == row["turn"] + 1:
                        next_hits.add(row["issued"])
        total["matched_sources"] += int(bool(all_hits))
        total["exclusive_sources"] += int(bool(exclusive))
    total["next_exclusive_sources"] = len(next_hits)
    total["distinct_requests"] = len(selected)
    total["multi_source_requests"] = sum(len(matching[k]) > 1 for k in selected)
    return total


def collect():
    sizes = Counter()
    first = Counter()
    full = Counter()
    details = []
    for run, history, archive in redecision.histories():
        record = inspect(history, compacted=False)
        require(record and record["calls"] == len(archive))
        sizes.update(runs=1, calls=record["calls"], batches=record["batches"])
        first.update(counts(record, first=True))
        full.update(counts(record, first=False))
        for row in record["rows"]:
            for opt in row["options"]:
                if opt["later"]:
                    details.append(
                        {
                            "run": run,
                            "turn": row["turn"],
                            "issued": row["issued"],
                            "first": row["first"],
                            **opt,
                        }
                    )
    require(sizes == {"runs": 24, "batches": 451, "calls": 898})
    require(first["origins"] == 21 and full["origins"] == 40)
    return {"sizes": sizes, "first": first, "all": full, "matches": details}


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), sort_keys=True))
    except Exception:  # noqa: BLE001
        raise SystemExit("Could not verify the proposal comparison.") from None
