"""Check dispatch-time metadata paths against later, independently bound page shapes."""

from __future__ import annotations

import json
from collections import Counter

from scripts import dispatch_comparison, drift_positions, redecision
from triage import (
    decision_columns,
    decision_drift,
    decision_metadata,
    dispatch_review,
    query_review,
    tool_coach,
    tool_retry_context,
    turn_replay,
)
from triage.redecision import require


def _page(req, reply, problems):
    """A token count only. Never recover arbitrary table cells from whitespace."""
    params = decision_columns.table_args(req)
    name = req["function"]["name"]
    if not params or not tool_retry_context._plain(req, reply) or reply.get("name") != name:
        return None
    status, text = turn_replay.visible_body(params, reply, name)
    if status != "verified":
        return None
    data = query_review._object(text)
    if query_review._classify("table", {**decision_columns._OPTIONAL, **params}, data) not in (
        "nonempty",
        "empty",
    ):
        return None
    count = data["count"]
    result = {"rows": count}
    width = len(params["columns"].split(","))
    tokens = [line.split() for line in data["rows"]]
    if tokens and all(len(row) == width for row in tokens):
        result["none_tokens"] = [
            {
                "column": problem["column"],
                "rows": sum(line[problem["column"] - 1] == "<none>" for line in tokens),
            }
            for problem in problems
        ]
    return result


def audit(history, archive):
    decision_drift._prefix(history, False)
    require(not history[-1].get("tool_calls"))
    counts, locations = Counter(), []
    for i, message in enumerate(history):
        if message["role"] != "assistant":
            continue
        turn, indices = dispatch_review._inventory(history[: i + 1])
        drafts = [(indices[r["id"]], r) for r in message.get("tool_calls") or ()]
        tables = [req for _, req in drafts if req["function"]["name"] == "kubernetes_tabular_query"]
        counts.update(
            turns=1,
            tables=len(tables),
            parsed=sum(decision_columns.table_args(req) is not None for req in tables),
        )
        locations.extend(decision_metadata.checks(turn, drafts))
    if not locations:
        return counts, []

    # Only after freezing positions, bind the actual later receipts in archive order.
    raw = {"messages": history, "tool_calls": archive, "result": history[-1]["content"]}
    slots, _ = drift_positions.positions(history, archive)
    order, _ = dispatch_comparison._freeze(history, static_checks=True)
    dispatch_comparison._check_originals(
        raw,
        history,
        {key: slots[i] for i, (key, _, _) in enumerate(order)},
        order,
        [e["issued"] for e in locations],
    )
    receipts = {p["issued"]: (p, r, m) for p, r, m in tool_coach._arrivals(history, latest_only=False)}
    for entry in locations:
        n = entry["issued"]
        pos, req, reply = receipts[n]
        require(
            pos["turn"] == entry["turn"] < pos["visible_from"]
            and order[n - 1][:2] == (req["id"], entry["turn"])
        )
        entry.update(archive=slots[n - 1], visible_from=pos["visible_from"])
        counts["calls"] += 1
        counts.update(p["map"] for p in entry["metadata"])
        page = _page(req, reply, entry["metadata"])
        if page is None:
            counts["unverified"] += 1
        else:
            entry["page"] = page
            counts["nonempty" if page["rows"] else "empty"] += 1
            counts["rows"] += page["rows"]
            counts["none_tokens"] += sum(col["rows"] for col in page.get("none_tokens", ()))
    return counts, locations


def collect():
    counts, runs = Counter(), {}
    for name, history, archive in redecision.histories():
        totals, rows = audit(history, archive)
        counts.update(totals)
        counts["runs"] += 1
        if rows:
            runs[name] = rows
    counts["affected_runs"] = len(runs)
    return {"counts": counts, "records": runs}


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), sort_keys=True, allow_nan=False))
    except Exception:  # noqa: BLE001 - no private request or receipt in the diagnostic
        raise SystemExit("Metadata path audit could not be verified.") from None
