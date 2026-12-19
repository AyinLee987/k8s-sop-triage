"""Offline evidence for a later tool change. Never evaluate an archived expression."""

from __future__ import annotations

import json
from collections import Counter

from scripts import drift_followup, redecision
from triage import metadata_receipt, tool_coach
from triage.metadata_projection import _TARGETS, _projection
from triage.metadata_receipt import _selection
from triage.metadata_receipt import issue as _issue
from triage.redecision import require

__all__ = ["_TARGETS", "_projection", "_selection", "audit", "collect"]


def _values(read):
    return metadata_receipt.values(read.args, read.reply, read.name, read.state)


def audit(history, archive):
    arrivals = list(tool_coach._arrivals(history, latest_only=False))
    entries = []
    for pos, req, reply in arrivals:
        if kind := _issue(pos, req):
            source = drift_followup._read(pos, req, reply)
            require(source and source.state in ("nonempty", "empty", "diagnostic"))
            entries.append((kind, source))
    if not entries:
        # Even negative controls must have complete replies and an aligned archive.
        return drift_followup.bind(history, archive, {"rows": []})["rows"]
    reads = [
        r
        for pos, req, reply in arrivals
        if req["function"]["name"] == "kubernetes_jq_query"
        and (r := drift_followup._read(pos, req, reply))
        and not r.problem
    ]
    rows = []
    for kind, origin in entries:
        peers = []
        for read in reads:
            if any(origin.args.get(k) != read.args.get(k) for k in ("namespace", "kind")):
                continue
            phase = (
                "later"
                if read.pos["turn"] >= origin.pos["visible_from"]
                else "earlier"
                if read.pos["visible_from"] <= origin.pos["turn"]
                else "parallel"
            )
            peer = {
                **read.pos,
                "phase": phase,
                "state": read.state,
                "same_selectors": all(
                    origin.args.get(k) == read.args.get(k) for k in ("label_selector", "field_selector")
                ),
            }
            if phase == "later" and (values := _values(read)):
                peer["values"] = values
            peers.append(peer)
        rows.append(
            {
                **origin.pos,
                "kind": kind,
                "text_filter": bool(origin.args.get("filter_pattern")),
                "peers": sorted(peers, key=lambda p: p["issued"]),
            }
        )
    return drift_followup.bind(history, archive, {"rows": rows})["rows"]


def collect():
    records = {}
    counts = Counter()
    for label, history, archive in redecision.histories():
        counts["runs"] += 1
        if rows := audit(history, archive):
            records[label] = rows
        for row in rows:
            later = [p for p in row["peers"] if p["phase"] == "later"]
            same = [p for p in later if p["same_selectors"]]
            visible = [p["values"] for p in same if p.get("values", {}).get("nonblank")]
            named = [v for v in visible if v["named"]]
            counts.update(
                origins=1,
                later_calls=len(later),
                with_jq=int(bool(later)),
                with_rows=int(any(p["state"] == "nonempty" for p in later)),
                same_selectors=int(bool(same)),
                value_visible=int(bool(visible)),
                named=int(bool(named)),
                no_selection=int(bool(not row["text_filter"] and any(not v["selected"] for v in named))),
            )
    return {"counts": counts, "records": records}


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), sort_keys=True, allow_nan=False))
    except Exception:  # noqa: BLE001
        raise SystemExit("Could not verify cross-tool metadata observations.") from None
