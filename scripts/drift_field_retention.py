"""Does the first verified read of a missing key still project a requested resource name?

Only questions about explicit fields are answered. A UID, other fields or an
object selector can also identify a row. No score, prompt or tool is changed.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import (
    drift_followup,
    drift_metadata_followup,
    drift_prefix_metadata,
    redecision,
)
from triage import decision_drift, tool_coach
from triage.redecision import require


def _first_values(pages):
    """Preserve the entire earliest batch with any nonblank value."""
    comparable = [p for p in pages if p["projection"]["nonblank"]]
    first = min((p["turn"] for p in comparable), default=None)
    return [p for p in comparable if p["turn"] == first]


def classify(columns, batch):
    """Each name comparison counts an originating request, not result rows."""
    named = any(part.partition(":")[2] == ".metadata.name" for part in columns.split(","))
    totals = Counter(origins=1, source_name=int(named))
    if not batch:
        totals["no_comparable_value"] += 1
        return totals
    totals["has_value"] += 1
    totals["page_links"] += len(batch)
    totals["table_filter"] += int(any(p["table_filter"] for p in batch))
    totals["jq_filter"] += int(any(p["projection"]["selected"] for p in batch))
    totals["filter_on_either_side"] += int(
        any(p["table_filter"] or p["projection"]["selected"] for p in batch)
    )
    names = [p["projection"]["named"] for p in batch]
    totals["mixed_name_pages"] += int(any(names) and not all(names))
    totals["row_comparison"] += int(any("comparison" in p for p in batch))
    totals["matched_some_revision"] += int(
        any(p.get("comparison", {}).get("with_revision", 0) > 0 for p in batch)
    )
    key = (("neither_named", "added_name"), ("no_direct_name", "kept_name"))[named][any(names)]
    totals[key] += 1
    return totals


def _origins(report):
    # The primary finding for a request may describe a selector or column.
    positions = {(a["turn"], a["issued"]) for a in decision_drift.first_verified(report)}
    return [m for m in report.get("metadata_checks", ()) if (m["turn"], m["issued"]) in positions]


def audit(history, archive):
    report = decision_drift.locate(history, compacted=False)
    require(report and report["last"] == "answer")
    first = _origins(report)
    if not first:
        return Counter()
    pages = drift_prefix_metadata.trace(history, first)
    bound = drift_metadata_followup.audit(history, archive)
    origins = {s["issued"]: s for s in bound}
    by_id = {p["issued"]: (p, req, r) for p, req, r in tool_coach._arrivals(history, latest_only=False)}
    totals = Counter(metadata_first=len(first))
    used = set()
    for item in first:
        n = item["issued"]
        pos, req, reply = by_id[n]
        if n not in origins or origins[n]["kind"] != "metadata_path":
            totals["unsupported"] += 1
            continue
        require(origins[n]["turn"] == item["turn"] == pos["turn"])
        source = drift_followup._read(pos, req, reply)
        if (
            not source
            or source.problem
            or source.state not in ("empty", "nonempty")
            or not decision_drift._namespace(source.args.get("namespace"))
        ):
            totals["unconfirmed_source"] += 1
            continue
        matches = [p for p in pages if p["prior_issued"] == n]
        peers = [
            p
            for p in origins[n]["peers"]
            if p["phase"] == "later" and p["same_selectors"] and p.get("values", {}).get("nonblank")
        ]
        known = {p["issued"]: p for p in peers}
        require(len(known) == len(peers) == len(matches) and known.keys() == {p["issued"] for p in matches})
        for p in matches:
            peer = known[p["issued"]]
            require(
                peer["values"] == p["projection"]
                and (peer["turn"], peer["visible_from"]) == (p["turn"], p["visible_from"])
            )
        batch = _first_values(matches)
        totals.update(classify(source.args["columns"], batch))
        used.update(p["issued"] for p in batch)
    totals["independent_pages"] += len(used)
    require(totals["origins"] + totals["unsupported"] + totals["unconfirmed_source"] == len(first))
    return totals


def run():
    totals = Counter()
    for _, history, archive in redecision.histories():
        totals["runs"] += 1
        totals.update(audit(history, archive))
    require(totals["runs"] == 24 and totals["origins"] == 8)
    require(totals["has_value"] + totals["no_comparable_value"] == totals["origins"])
    for key in ("kept_name", "neither_named", "added_name", "no_direct_name"):
        totals.setdefault(key, 0)
    require(
        sum(totals[k] for k in ("kept_name", "neither_named", "added_name", "no_direct_name"))
        == totals["has_value"]
    )
    return totals


if __name__ == "__main__":
    try:
        print(json.dumps(run(), sort_keys=True))
    except Exception:  # noqa: BLE001 - no raw transcript on failure
        raise SystemExit("Field retention could not be verified.") from None
