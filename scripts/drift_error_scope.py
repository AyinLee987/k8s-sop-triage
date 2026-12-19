"""Reconcile typed dispatch errors and inner query failures on the pinned cohort.

This is a retrospective sensitivity analysis. Archive data never enter a draft,
and an error token in a successful data row is not an error observation.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import decision_drift as cli
from scripts import dispatch_comparison, redecision, tool_coach_replay
from triage import (
    coach_feedback,
    decision_drift,
    decision_selectors,
    holmes_io,
    log_retry,
    query_arguments,
    query_review,
    tool_coach,
    tool_evidence,
    trajectory,
)
from triage.redecision import require

_TIME = "Error fetching logs: Unknown string format: null"


def _table_drafts(checks, sent, errors, category):
    """Bind one kind of draft finding to its own diagnostic, never another problem on that request."""
    require(category in ("columns", "selector"))
    diagnoses = {
        (e["turn"], e["issued"]): e["visible_from"]
        for e in errors
        if e["layer"] == "body" and e["category"] == category
    }
    drafts = {}
    for check in checks:
        turn, n = key = check["turn"], check["issued"]
        require(type(turn) is int and type(n) is int and 1 <= n <= len(sent))
        if check["stage"] == "draft":
            _, origin, tool, params = sent[n - 1]
            require(key not in drafts and origin == turn and tool == "kubernetes_tabular_query")
            row = {"turn": turn, "issued": n}
            if category == "columns":
                positions = [p["column"] for p in check["problems"]]
                require(positions and all(type(i) is int and i >= 1 for i in positions))
                require(positions == sorted(set(positions)))
                row["columns"] = positions
            else:
                form = decision_selectors._FORMS.get(params.get("field_selector"))
                require(form and form == check["selector"])
                row["selector"] = form
            drafts[key] = row
            continue
        # A broad archive category includes valid numeric indices out of bounds.
        # Require the separate exact first-column check on the visible reply too.
        require(check["stage"] == "reply" and key in drafts and key in diagnoses)
        row = drafts[key]
        require("visible_from" not in row and diagnoses[key] > turn)
        if category == "columns":
            require(holmes_io._same_json(check["column"], row["columns"][0]))
        else:
            require(check["field"] == "field_selector")
        require(holmes_io._same_json(check["visible_from"], diagnoses[key]))
        row["visible_from"] = diagnoses[key]
    return [drafts[k] for k in sorted(drafts)]


def _review_split(report):
    # Keep the earlier series byte-compatible if all actions are locally checkable.
    items = decision_drift.actions(report)
    review = {e["turn"] for e in items if not decision_drift.locally_checkable(e)}
    if not review:
        return {}
    local = {e["turn"] for e in items if decision_drift.locally_checkable(e)}
    return {"review_turns": sorted(review), "local_turns": sorted(local)}


def audit(history, archive):
    return _reconcile(history, archive)[1]


def _reconcile(history, archive):
    original = decision_drift.locate(history, compacted=False)
    require(original and original["last"] == "answer")
    cli._check_steps(history, original)
    order, notices = dispatch_comparison._freeze(history, static_checks=True)
    times = sorted(n for n, row in notices.items() if row["category"] == "log_time")
    old = {e["issued"]: e for e in original["errors"]}
    require(len(old) == len(original["errors"]))
    # The two sets above are frozen using the messages only. Bind receipts after that.
    raw = {"messages": history, "tool_calls": archive, "result": history[-1]["content"]}
    by_id = {c["tool_call_id"]: i for i, c in enumerate(archive, 1)}
    sent = tool_coach_replay._requests(history, archive)
    queries = {r["call"]: r for r, _ in query_review._bound_queries(raw, trajectory.review(raw))}
    expected = {i for i, c in enumerate(archive, 1) if c["tool_name"] in query_review.TOOLS}
    require(set(queries) == expected and len(order) == len(sent) == len(archive))
    logs = [n for n, (_, _, tool, _) in enumerate(sent, 1) if tool == log_retry.TOOL]
    seen = set()
    errors = []
    for pos, req, reply in tool_coach._arrivals(history, latest_only=False):
        n, t, when = pos["issued"], pos["turn"], pos["visible_from"]
        slot, turn, name, params = sent[n - 1]
        call = archive[slot - 1]
        result = call["result"]
        require(n not in seen and turn == t and order[n - 1][:2] == (req["id"], t))
        require(by_id[req["id"]] == slot and query_arguments.receipt_consistent(call, req, reply))
        seen.add(n)
        prior = old.get(n)
        if prior:
            require((t, when) == (prior["turn"], prior["visible_from"]))
        if result.get("status") == "error":
            require(name == log_retry.TOOL)
            if result.get("error") == _TIME:
                category = "time"
                require(n in times)
            elif result.get("error") == log_retry.REPEAT_TEXT:
                category = "repeat"
            else:
                require(prior and prior["kind"] in ("log_unquoted", "log_missing_value"))
                category = prior["kind"]
            require(all(tool_evidence.agrees_with_error(v, result["error"]) for v in (call, reply, result)))
            layer = "client"
        else:
            require(result.get("status") in ("success", "no_data"))
            require(not tool_evidence.result_problem(call, params or {}, message=reply))
            if slot not in queries:
                require(not prior)
                continue
            query = queries[slot]
            require((query["turn"], query["visible_from"]) == (t, when))
            require(coach_feedback.supports_hint(req, reply, call, mode=coach_feedback.ARGUMENT_MODE))
            category = query["category"]
            if category in ("nonempty", "empty"):
                require(not prior)
                continue
            require(category in query_review.ERRORS)
            layer = "body"
        if prior:
            require(prior["kind"] == category or (prior["kind"], category) == ("query_unquoted", "kind"))
        errors.append({**pos, "layer": layer, "category": category, "original": bool(prior)})
    dispatch_comparison._check_originals(raw, history, by_id, order, logs)
    require(len(seen) == len(order) and {e["issued"] for e in errors if e["original"]} == set(old))
    columns = _table_drafts(original.get("column_checks", ()), sent, errors, "columns")
    selectors = _table_drafts(original.get("selector_checks", ()), sent, errors, "selector")
    return original, {
        "decisions": original["turns"],
        "calls": len(order),
        "queries": len(queries),
        "logs": len(logs),
        "errors": sorted(errors, key=lambda e: e["issued"]),
        "issue_turns": sorted({e["turn"] for e in original["syntax"] + original["events"]}),
        "time_drafts": [{"issued": n, "turn": order[n - 1][1]} for n in times],
        **({"column_drafts": columns} if columns else {}),
        **({"selector_drafts": selectors} if selectors else {}),
        **({"metadata_drafts": original["metadata_checks"]} if original.get("metadata_checks") else {}),
        **_review_split(original),
    }


def summarize(records):
    counts, categories = Counter(), Counter()
    column_counts, overlap = Counter(), Counter()
    action_counts, action_overlap = Counter(), Counter()
    local_counts, local_overlap = Counter(), Counter()
    by_layer = {}
    for row in records.values():
        counts.update({k: row[k] for k in ("decisions", "calls", "queries", "logs")})
        counts["runs"] += 1
        errors = row["errors"]
        categories.update(e["category"] for e in errors)
        existing = set(row["issue_turns"])
        expanded = existing | {e["turn"] for e in row["time_drafts"]}
        drafts = row.get("column_drafts", ())
        # Count all investigations in the extended series, even without a column draft.
        extended = expanded | {d["turn"] for d in drafts}
        selectors = row.get("selector_drafts", ())
        metadata = row.get("metadata_drafts", ())
        if metadata:
            action_counts["metadata_drafts"] += len(metadata)
        table = [*drafts, *selectors, *metadata]
        actions = extended | {d["turn"] for d in table}
        if "review_turns" in row:
            local = set(row["local_turns"])
            require(local | set(row["review_turns"]) == actions)
        else:
            local = actions
        local_counts.update(runs=int(bool(local)), turns=len(local))
        action_counts.update(
            selector_drafts=len(selectors),
            selector_matched=sum("visible_from" in d for d in selectors),
            table_drafts=len({(d["turn"], d["issued"]) for d in table}),
            table_matched=len({(d["turn"], d["issued"]) for d in table if "visible_from" in d}),
            action_turns=len(actions),
            action_runs=int(bool(actions)),
        )
        column_counts.update(
            drafts=len(drafts),
            columns=sum(len(d["columns"]) for d in drafts),
            matched=sum("visible_from" in d for d in drafts),
            with_column_turns=len(extended),
            with_column_runs=int(bool(extended)),
        )
        counts.update(
            issue_turns=len(existing),
            with_time_turns=len(expanded),
            issue_runs=int(bool(existing)),
            with_time_runs=int(bool(expanded)),
            time_drafts=len(row["time_drafts"]),
        )
        for mode, group in (
            ("original", [e for e in errors if e["original"]]),
            ("client", [e for e in errors if e["layer"] == "client"]),
            ("body", [e for e in errors if e["layer"] == "body"]),
            ("all", errors),
        ):
            arrivals = {e["visible_from"] for e in group}
            overlap[mode] += len(extended & arrivals)
            action_overlap[mode] += len(actions & arrivals)
            local_overlap[mode] += len(local & arrivals)
            by_layer.setdefault(mode, Counter()).update(
                failures=len(group),
                runs=int(bool(group)),
                arrival_turns=len(arrivals),
                issue_overlap=len(existing & arrivals),
                with_time_overlap=len(expanded & arrivals),
            )
    return {
        "version": 1,
        "totals": counts,
        "categories": categories,
        "by_layer": by_layer,
        **(
            {"column_scope": {**column_counts, "with_column_overlap": overlap}}
            if column_counts["drafts"]
            else {}
        ),
        **(
            {"action_scope": {**action_counts, "action_overlap": action_overlap}}
            if action_counts["selector_drafts"] or action_counts["metadata_drafts"]
            else {}
        ),
        **(
            {"local_scope": {**local_counts, "overlap": local_overlap}}
            if any("review_turns" in row for row in records.values())
            else {}
        ),
        "records": records,
    }


def collect():
    return summarize({name: audit(history, archive) for name, history, archive in redecision.histories()})


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), sort_keys=True, allow_nan=False))
    except Exception:  # noqa: BLE001 - no body or argument text in failure output
        raise SystemExit("Could not reconcile the pinned tool outcomes.") from None
