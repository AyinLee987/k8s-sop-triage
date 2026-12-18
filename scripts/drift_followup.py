"""Retrospective follow-ups of localized actions, never inputs to the locator or a grade."""

from __future__ import annotations

import json
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import dispatch_comparison, drift_positions, drift_relaxed_rows, redecision
from triage import (
    decision_drift,
    decision_filters,
    decision_log_time,
    decision_recovery,
    dispatch_arguments,
    holmes_io,
    log_funnel,
    log_stages,
    query_arguments,
    query_review,
    table_columns,
    tool_coach,
    tool_retry_context,
    trajectory,
    turn_replay,
)
from triage.redecision import require

_LOG = "fetch_pod_logs"


@dataclass(frozen=True, repr=False)
class Read:
    pos: dict
    name: str
    args: dict
    problem: str | None
    state: str
    reply: dict

    def same_target(self, other):
        # Broad control only. A resource kind does not specify a Kubernetes object.
        if self.name != other.name or self.args.get("namespace") != other.args.get("namespace"):
            return False
        if self.name == _LOG:
            return self.args["pod_name"] == other.args["pod_name"]
        return self.args["kind"].lower() == other.args["kind"].lower()


def _read(pos, request, reply):
    fn = request["function"]
    name = fn["name"]
    if name not in query_review.TOOLS and name != _LOG:
        return None
    args = query_review._object(fn["arguments"])
    plain = reply.get("name") == name and tool_retry_context._plain(request, reply)
    if args is None:
        if not (problem := dispatch_arguments.diagnose(fn)):
            return None
        reason = "unquoted" if problem.quoted else "missing_value"
        bound = plain and (
            tool_coach._log(pos, request, reply) if name == _LOG else query_arguments.visible(request, reply)
        )
        return Read(pos, name, problem.params, reason, "diagnostic" if bound else "unverified", reply)
    if name == _LOG:
        expanded = decision_log_time._expanded(args)
        if not log_stages._request_service(expanded):
            return None
        if decision_log_time._matches(request, reply):
            state = "diagnostic"
        elif log_stages._scope(args):
            state = tool_retry_context._response(request, reply, name, args)
        else:
            state = "unverified"
    else:
        kind = query_review.TOOLS[name]
        if not query_review._valid_query(kind, dict.fromkeys(query_review._FIELDS[kind]) | args):
            return None
        state = tool_retry_context._response(request, reply, name, args)
    return Read(pos, name, args, None, state, reply)


def _changed(before, after):
    return sorted(
        k
        for k in before.keys() | after.keys()
        if k not in before or k not in after or not holmes_io._same_json(before[k], after[k])
    )


def _relation(action, source, other, changed, address):
    """A narrowly edited request still need not have returned the intended evidence."""
    if source.problem == "missing_value" or other.problem:
        return "unknown"
    kind = action["kind"]
    if kind == "invalid_arguments":
        if source.problem == "unquoted" and not changed:
            return "quote_only"
    elif kind == "literal_log_time":
        if sorted(action["fields"]) == changed and log_stages._scope(decision_log_time._expanded(other.args)):
            return "time_only"
    elif kind == "empty_by_construction":
        if changed == ["exclude_filter"] and not other.args.get("exclude_filter"):
            return "clear_exclusion_only"
    elif kind == "invalid_field_selector":
        if changed == ["field_selector"] and not other.args.get("field_selector"):
            return "clear_selector_only"
    elif kind == "invalid_column_path" and (plan := table_columns._columns(source.args)):
        if holmes_io._same_json(other.args, plan[2]):
            return "repair_columns_only"
        if holmes_io._same_json(other.args, plan[3]):
            return "drop_columns"
    elif kind == "repeated_address_access" and changed == ["jq_expr"] and address:
        return "address_projection"
    return "other" if changed else "unchanged"


_NARROW = {
    "quote_only",
    "time_only",
    "clear_exclusion_only",
    "clear_selector_only",
    "repair_columns_only",
    "address_projection",
}


def _text_check(action, source, other):
    """Recheck only visible content. Do not apply an invented time window or a missing value."""
    state, body = turn_replay.visible_body(other.args, other.reply, _LOG)
    require(state == "verified")
    totals = log_funnel.visible_totals(other.args, body)
    facts = {k: totals[k] for k in ("shown", "available")}
    original = decision_log_time._expanded(source.args)
    if source.problem == "missing_value":
        return {**facts, "test": "missing_value"}
    if not (original["filter"] or original["exclude_filter"]):
        return {**facts, "test": "no_condition"}
    test = "as_written"
    if action["kind"] == "empty_by_construction":
        # The two predicates together are impossible. Ask about inclusion separately.
        original["exclude_filter"] = None
        test = "include_only"
    elif source.problem == "unquoted":
        test = "if_quoted"
    removed = drift_relaxed_rows._removed(original, other.args, body, totals)
    if removed is None:
        return {**facts, "test": "unverified"}
    return {**facts, "test": test, "hits": totals["shown"] - len(removed)}


def _peer(action, source, other, addresses):
    pos = other.pos
    if pos["visible_from"] <= source.pos["turn"]:
        phase = "earlier"
    elif pos["turn"] >= source.pos["visible_from"]:
        phase = "later"
    else:
        phase = "parallel"
    changed = _changed(source.args, other.args)
    address = (source.pos["issued"], pos["issued"]) in addresses
    relation = _relation(action, source, other, changed, address)
    row = {**pos, "phase": phase, "state": other.state, "relation": relation}
    if source.problem != "missing_value" and not other.problem:
        row["changed"] = changed
    if other.name == _LOG and other.state == "nonempty":
        row.update(_text_check(action, source, other))
    if address:
        row["address_seen"] = True
    return row


def _entry(action, reads, addresses, last):
    source = reads[action["issued"]]
    require(source.pos["turn"] == action["turn"] and source.pos["visible_from"] <= last)
    peers = [
        _peer(action, source, other, addresses)
        for other in reads.values()
        if other is not source and other.same_target(source)
    ]
    after = [r for r in peers if r["phase"] == "later"]
    pages = [r for r in after if r["state"] == "nonempty"]
    narrow = [r for r in pages if r["relation"] in _NARROW and source.state in ("empty", "diagnostic")]
    hits = [r for r in pages if r.get("hits")]
    return {
        **source.pos,
        "kind": action["kind"],
        "origin": source.state,
        "tool": "log" if source.name == _LOG else query_review.TOOLS[source.name],
        "opportunity": source.pos["visible_from"] < last,
        "peers": peers,
        "first_query": decision_filters._first(after, "turn"),
        "first_rows": decision_filters._first(pages, "visible_from"),
        "first_narrow": decision_filters._first(narrow, "visible_from"),
        "first_text": decision_filters._first(hits, "visible_from"),
    }


def inspect(history):
    # The locator finishes before any post-hoc comparisons. Only complete investigations here.
    view = decision_drift.locate(history, compacted=False)
    require(view and view["last"] == "answer")
    actions = [a for a in decision_drift.actions(view) if decision_drift.locally_checkable(a)]
    arrivals = tool_coach._arrivals(history, latest_only=False)
    require(len(arrivals) == view["calls"])
    reads = {p["issued"]: r for p, req, reply in arrivals if (r := _read(p, req, reply))}
    addresses = set()
    if any(a["kind"] == "repeated_address_access" for a in actions):
        for origin, page, fields, missing, _ in decision_recovery._endpoints(history, arrivals):
            if "addresses" in fields and not missing and page["turn"] >= origin["visible_from"]:
                addresses.add((origin["issued"], page["issued"]))
    ids = {p["issued"]: req["id"] for p, req, _ in arrivals}
    answer = history[-1]["content"]
    rows = []
    for action in actions:
        n = action["issued"]
        if n is None:
            rows.append(
                {"turn": action["turn"], "issued": None, "kind": action["kind"], "opportunity": False}
            )
            continue
        row = _entry(action, reads, addresses, view["turns"])
        row["id_literal"] = ids[n] in answer
        rows.append(row)
    return {
        "submitted": view["turns"],
        "readable": bool(trajectory.parse_report({"result": answer})),
        "rows": rows,
    }


def audit(history, archive):
    record = inspect(history)
    slots, _ = drift_positions.positions(history, archive)
    checked = set()
    for row in record["rows"]:
        if row["issued"] is None:
            continue
        for event in (row, *row["peers"]):
            n = event["issued"]
            checked.add(n)
            event["archive"] = slots[n - 1]
    if checked:
        order, _ = dispatch_comparison._freeze(history, static_checks=True)
        raw = {"messages": history, "tool_calls": archive, "result": history[-1]["content"]}
        # The client records {} and an outer success on malformed table/jq requests.
        # Bind that specific diagnostic separately. Normal query checks require valid JSON.
        requests, replies = holmes_io.completed_tools(history)
        usual = []
        for n in sorted(checked):
            key = order[n - 1][0]
            req, reply, saved = requests[key], replies[key], archive[slots[n - 1] - 1]
            fn = req["function"]
            if fn["name"] in query_review.TOOLS and query_review._object(fn["arguments"]) is None:
                require(query_arguments.receipt_consistent(saved, req, reply))
                require(query_arguments.confirmed(req, reply, saved))
            else:
                usual.append(n)
        dispatch_comparison._check_originals(
            raw, history, {key: slots[i] for i, (key, _, _) in enumerate(order)}, order, usual
        )
    return record


def count(record):
    tools = [r for r in record["rows"] if r["issued"] is not None]
    later = [p for r in tools for p in r["peers"] if p["phase"] == "later" and p["state"] == "nonempty"]
    counts = Counter(
        investigations=1,
        readable=int(record["readable"]),
        flagged=int(bool(record["rows"])),
        terminal=len(record["rows"]) - len(tools),
        tools=len(tools),
        nonempty_links=len(later),
        distinct_later_pages=len({p["issued"] for p in later}),
    )
    for r in tools:
        counts["origin_" + r["origin"]] += 1
        counts["opportunity"] += int(r["opportunity"])
        counts["id_literal"] += int(r["id_literal"])
        for key in ("first_query", "first_rows", "first_narrow", "first_text"):
            counts[key] += int(bool(r[key]))
    return counts


def collect():
    summary, records = Counter(), {}
    for label, history, archive in redecision.histories():
        record = audit(history, archive)
        summary.update(count(record))
        if record["rows"]:
            records[label] = record
    return {"counts": dict(summary), "records": records}


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), allow_nan=False, sort_keys=True))
    except Exception:  # noqa: BLE001 - fail closed on private archives
        raise SystemExit("Cannot verify action follow-ups.") from None
