"""What the first decision after a verified problem actually returned.

Complete, uncompacted learning histories only. Issue order defines a batch.
Evidence for that batch is read without the following assistant message.
A comparable target need not be the same object, task, or intended repair.
"""

from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import (
    drift_first_followup,
    drift_followup,
    drift_metadata_first,
    drift_prefix_metadata,
    drift_statement_windows,
    redecision,
)
from triage import decision_drift, endpoint_progress, tool_coach
from triage.redecision import require


def _page_facts(prefix, report, turn):
    """Index each individual result, including ties. Never choose a global best page."""
    facts = defaultdict(dict)
    for key, pages in drift_first_followup.trace_pages(prefix, report):
        for p in pages:
            if p["turn"] != turn:
                continue
            require(p["visible_from"] == turn + 1)
            item = facts[p["prior_issued"], p["issued"]]
            if key == "metadata_pages":
                item["values"] = p["projection"]["nonblank"]
                item["matched_rows"] = p.get("comparison", {}).get("with_revision")
            elif key == "selector_pages":
                item["cleared_selectors"] = p["cleared"]
            elif key == "log_pages":
                item["log_rows"] = p["shown"]
                item["text_hits"] = p.get("hits")
            elif key == "container_pages":
                item["objects"] = p["objects"]
                item["second_visible"] = p["second_visible"]
    for p in drift_metadata_first.queries(prefix, report.get("metadata_checks", ())):
        if p["turn"] == turn:
            item = facts[p["prior_issued"], p["issued"]]
            item["projection"] = p.get("projection", {}).get("target", "table")
            item["selectors_changed"] = bool(p["changed_selectors"])
            item["row_filter"] = p["original_filter"]
            item["selected"] = p.get("projection", {}).get("selected")
    for group in endpoint_progress.at_decision(prefix):
        for p in group["pages"]:
            if p["issued"] not in group["new_pages"]:
                continue
            for origin in group["errors"]:
                if origin["visible_from"] <= turn:
                    facts[origin["issued"], p["issued"]].update(fields=p["fields"], missing=p["missing"])
    return facts


def _compare(source, other, action, facts):
    namespace = source.args.get("namespace")
    if other is None or not decision_drift._namespace(namespace) or namespace == "null":
        return None
    if source.same_target(other):
        mode = "same"
    elif (
        source.name != other.name
        and drift_followup._LOG not in (source.name, other.name)
        and (
            source.args.get("namespace") == other.args.get("namespace")
            and source.args["kind"].lower() == other.args["kind"].lower()
        )
    ):
        mode = "switch"
    else:
        return None
    # For invalid JSON the target is only a hypothesis from a local parse.
    # Never claim a successful recovery based on repaired parameters.
    if mode == "switch":
        relation = "switch"
    else:
        changed = drift_followup._changed(source.args, other.args)
        address = "addresses" in facts.get((source.pos["issued"], other.pos["issued"]), {}).get("fields", ())
        relation = drift_followup._relation(action, source, other, changed, address)
    return {
        **other.pos,
        "mode": mode,
        "state": other.state,
        "relation": relation,
        "conditional": bool(source.problem or other.problem),
        **facts.get((source.pos["issued"], other.pos["issued"]), {}),
    }


def _next(prefix, report, first, turn):
    arrivals = {
        p["issued"]: (p, req, reply) for p, req, reply in tool_coach._arrivals(prefix, latest_only=False)
    }
    latest = [entry for entry in arrivals.values() if entry[0]["turn"] == turn]
    require(latest and all(p["visible_from"] == turn + 1 for p, _, _ in latest))
    facts = _page_facts(prefix, report, turn)
    choices = [(req["function"], drift_followup._read(pos, req, reply)) for pos, req, reply in latest]
    rows = []
    for action in first:
        n = action["issued"]
        pos, req, reply = arrivals[n]
        require(pos["turn"] == action["turn"] and pos["visible_from"] == turn)
        source = drift_followup._read(pos, req, reply)
        require(source is not None)
        original = req["function"]
        peers = []
        for fn, other in choices:
            peer = _compare(source, other, action, facts)
            if peer:
                peer["repeat"] = all(fn[k] == original[k] for k in ("name", "arguments"))
                peers.append(peer)
        rows.append({**pos, "kind": action["kind"], "peers": peers})
    return [p["issued"] for p, _, _ in latest], rows


def audit(history, archive):
    """Freeze the next batch, check later metadata separately, and bind all cited receipts."""
    windows = drift_statement_windows.positions(history)
    batches = windows["batches"]
    if not batches:
        return windows, None
    origin = batches[0]
    turn = origin["turn"] + 1
    drafts = [i for i, m in enumerate(history) if m["role"] == "assistant"]
    report = decision_drift.locate(history[: drafts[turn - 1] + 1], compacted=False)
    first = decision_drift.first_verified(report)
    require([r["issued"] for r in first] == origin["issued"])
    if turn == len(drafts):
        calls = []
        rows = [
            {"turn": turn - 1, "issued": a["issued"], "visible_from": turn, "kind": a["kind"], "peers": []}
            for a in first
        ]
    else:
        calls, rows = _next(history[: drafts[turn]], report, first, turn)

    # Keep later sightings out of the decision. This reader requires the
    # same selectors, but does not certify object UID or resource version.
    later = drift_prefix_metadata.trace(history, first)
    for row in rows:
        if row["kind"] != "metadata_path":
            continue
        pages = [p for p in later if p["prior_issued"] == row["issued"]]
        require(
            [p["issued"] for p in pages if p["turn"] == turn]
            == [p["issued"] for p in row["peers"] if p.get("values")]
        )
        when = min((p["turn"] for p in pages), default=None)
        row["first_values"] = [
            {"turn": p["turn"], "issued": p["issued"], "visible_from": p["visible_from"]}
            for p in pages
            if p["turn"] == when
        ]

    result = {"turn": turn, "calls": calls, "public_text": turn in windows["public_turns"], "rows": rows}
    drift_followup.bind(history, archive, result, additional=[p["issued"] for p in later])
    return windows, result


def counts(records):
    total = Counter()
    for record in records:
        checked = set()
        for row in record["rows"]:
            peers = row["peers"]
            checked.update(p["issued"] for p in peers)
            same = [p for p in peers if p["mode"] == "same"]
            switched = [p for p in peers if p["mode"] == "switch"]
            nonempty = [p for p in same if p["state"] == "nonempty"]
            total.update(
                actions=1,
                next_answer=not record["calls"],
                links=len(peers),
                no_comparable=bool(record["calls"]) and not peers,
                same=bool(same),
                switched=bool(switched),
                repeat=any(p["repeat"] for p in same),
                conditional=any(p["conditional"] for p in peers),
                same_nonempty=bool(nonempty),
                nonempty=any(p["state"] == "nonempty" for p in peers),
                switched_metadata=bool(switched) and row["kind"] == "metadata_path",
                switched_metadata_other_scope=any(p.get("selectors_changed") for p in switched),
                dropped=any(p["relation"] == "drop_columns" for p in nonempty),
                partial=any(p.get("missing") for p in nonempty),
                missing_projection=any(
                    p.get("projection") == "not_projected" and p["state"] == "nonempty" for p in switched
                ),
                switch_values=any(p.get("values") for p in switched),
                later_first_values=any(p["turn"] > record["turn"] for p in row.get("first_values", [])),
                log_pages=any(p.get("log_rows") for p in peers),
                selector_pages=any(p.get("cleared_selectors") for p in peers),
                container_pages=any("objects" in p for p in peers),
            )
        total.update(distinct_calls=len(checked), next_calls=len(record["calls"]))
    return dict(total)


def collect():
    batches, first, records = [], [], {}
    runs = 0
    for label, history, archive in redecision.histories():
        runs += 1
        windows, result = audit(history, archive)
        batches.extend(windows["batches"])
        if result:
            require(label not in records)
            records[label] = result
            first.append(windows["batches"][0])
    return {
        "runs": runs,
        "all_windows": drift_statement_windows._tally(batches),
        "first_windows": drift_statement_windows._tally(first),
        "counts": counts(records.values()),
        "records": records,
    }


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), sort_keys=True, allow_nan=False))
    except Exception:  # noqa: BLE001 - failures may contain private tool arguments
        sys.exit("Could not verify the first post-issue decisions.")
