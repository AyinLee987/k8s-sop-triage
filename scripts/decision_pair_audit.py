"""Cross-check prefix-only pairs against the separately verified historical receipts."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import decision_monitor_value, dispatch_comparison, dispatch_coverage
from triage import decision_pair, holmes_io

_require = dispatch_coverage._require


def _timeline(history):
    pairs = {}
    turns = 0
    for end, msg in enumerate(history):
        if msg["role"] != "assistant":
            continue
        if not turns:
            turns = 1
            continue
        note = decision_pair.inspect(history[:end])
        _require(note["state"] == "reviewed" and note["through_turn"] == turns)
        for row in note["matches"]:
            issued = row["issued"]
            _require(issued not in pairs)
            pairs[issued] = {**row, "turn": turns}
        turns += 1
    return pairs, turns - 1


def _check(pairs, rows):
    counts = Counter()
    covered = set()
    for row in rows:
        if not row.get("before") or not row.get("after"):
            continue
        n = row["issued"]
        _require(n not in covered)
        covered.add(n)
        if n not in pairs:
            counts["unmatched"] += 1
            _require(
                row["before"]
                in (
                    "query_static",
                    "endpoint",
                    "table_retry",
                    "table_columns",
                    "arguments",
                    "log_retry",
                    "log_repeat",
                    "log_filter",
                    "log_time",
                    "log_target",
                    "log_envelope",
                )
            )
            counts["unmatched_" + row["before"]] += 1
            _require(
                row["after"]
                in (
                    "log_unquoted",
                    "log_missing_value",
                    "query_unquoted",
                    "jq_index",
                    "jq_iterate",
                    "jq_syntax",
                    "columns",
                    "selector",
                    "literal_filter",
                )
            )
            counts["unmatched_reply_" + row["after"]] += 1
            continue
        item = pairs[n]
        _require(
            item["diagnostic"] == row["after"]
            and item["position"] == row["position"]
            and item["turn"] == row["turn"] == row["visible_from"] - 1
        )
        kind = item["support"]
        _require(kind in ("specific", "compatible"))
        if row["before"] == "query_static":
            _require(kind == "specific" and row["static_outcome"] == "exact")
        _require((kind == "compatible") == (row["before"] == "arguments"))
        counts[kind] += 1
        _require(item["tool"] in ("table", "jq", "logs"))
        counts[kind + "_" + item["tool"]] += 1
    _require(pairs.keys() <= covered)
    counts["same_request"] = len(covered)
    return counts


def _freeze(record):
    base = decision_monitor_value._freeze(record)
    pairs, batches = _timeline(holmes_io.evidence_history(record))
    ledger = dispatch_comparison.audit(record, static_checks=True)
    _require(ledger["total_tokens"] == base["total_tokens"])
    return {**base, "counts": _check(pairs, ledger["rows"]), "batches": batches}


def summarize(rows, labels):
    base = decision_monitor_value.summarize(rows, labels)["counts"]["base"]
    remaining = {n for n, row in rows.items() if not (row["tools"] or row["answer"])}
    counts = Counter()
    for row in rows.values():
        counts.update(row["counts"])
    groups = {}
    for key in ("specific", "compatible", "same_request", "either"):
        selected = {
            n
            for n, row in rows.items()
            if (
                row["counts"]["specific"] + row["counts"]["compatible"]
                if key == "either"
                else row["counts"][key]
            )
        }
        added = selected & remaining
        groups[key] = {
            "runs": len(selected),
            "added": len(added),
            "added_failed": sum(not labels[n]["passed"] for n in added),
        }
    return {
        "base": base,
        "batches": sum(row["batches"] for row in rows.values()),
        "requests": counts,
        "groups": groups,
    }


def collect():
    rows, labels, checks = dispatch_coverage._checked(_freeze)
    return {"version": 1, "historical_edits_executed": 0, **checks, **summarize(rows, labels)}


def main():
    try:
        report = collect()
    except Exception:  # noqa: BLE001 - summaries only
        raise SystemExit("Could not reconcile the review pairs.") from None
    print(json.dumps(report, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
