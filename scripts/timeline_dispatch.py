"""Build a private local index of pending checks and later receipts. No grade lookup or raw text."""

from __future__ import annotations

from scripts import dispatch_comparison
from triage import (
    container_evidence,
    endpoint_retry,
    holmes_io,
    table_dispatch,
    tool_checklist,
)


def _require(ok):
    if not ok:
        raise ValueError("cannot reconcile dispatch timeline")


def _counts(source, keys):
    result = {k: source[k] for k in keys}
    _require(all(holmes_io.valid_counter(n) for n in result.values()))
    return result


def _log_facts(event):
    # Keep the original page's counts. A previous snapshot or the presence
    # of duplicate text cannot establish how many rows this request returned.
    if "empty" in event:
        rows = _counts(event["empty"], ("total", "matched", "excluded"))
        total, matched, excluded = rows.values()
        _require(excluded <= matched <= total)
        stage = (
            "source"
            if not total
            else "include"
            if not matched
            else "exclude"
            if matched == excluded
            else "time"
        )
        return {"kind": "empty", "stage": stage, **rows}
    reply = event.get("log_reply", {})
    if reply.get("repeat_text") is True:
        return {"kind": "repeat_text"}
    if "shown" in reply:
        return {"kind": "page", **_counts(reply, ("shown", "available", "total"))}
    return None


def _facts(event, item, tables, endpoints):
    if event.get("response") != "verified":
        return None
    if event["tool"] == "fetch_pod_logs":
        return _log_facts(event)
    query = event.get("query_facts")
    if not query or query["stderr"] is not False:
        return None
    early = item["before"]
    facts = _counts(query, ("count",))
    call = item["call"]
    if early["category"] in ("table_columns", "table_retry"):
        table = tables[call]
        retry = early["category"] == "table_retry"
        _require(table.get("retry", False) is retry)
        _require(table["issued"] == item["issued"] and [table["prior_call"]] == early["prior"])
        _require(table["issue"] == early["reason"] and table["turn"] == item["turn"])
        _require(all(type(n) is int and n > 0 for n in table["columns"]))
        return {
            "kind": "container_retry" if retry else "reduced_table",
            **facts,
            "columns": list(table["columns"]),
            "filtered": table["text_filter"],
        }
    if early["category"] == "endpoint" and "counts" in event.get("endpoint_reply", {}):
        decision = endpoints[call]
        _require(decision["turn"] == item["turn"] and decision["controls"] == sorted(early["prior"]))
        _require(set(decision["dropped"]) <= {"address", "ports"})
        counts = _counts(
            event["endpoint_reply"]["counts"],
            ("slice_rows", "address_entries", "ready_addressed", "joint_ready", "slices_with_ports"),
        )
        return {"kind": "slices", **facts, **counts, "dropped": list(decision["dropped"])}
    return {"kind": "query", **facts}


def _attach_observations(messages, slots, events, pairs):
    # Only fill the gap where no after-reply hint exists. Do not read grades,
    # archive status, or outcomes of a later retry to describe this return.
    quiet = [p for p in pairs if p["before"] and not p["receipt"]["code"]]
    categories = {p["before"]["category"] for p in quiet}
    tables, endpoints = {}, {}
    if categories.intersection({"table_columns", "table_retry"}):
        tables = {r["call"]: r for r in table_dispatch.checks(messages, slots)}
    if "endpoint" in categories:
        endpoints = {r["call"]: r for r in endpoint_retry.scan(messages, slots)["decisions"]}
    for item in quiet:
        if facts := _facts(events[item["call"] - 1], item, tables, endpoints):
            item["receipt"]["facts"] = facts


def _container_links(raw, events, pairs):
    # A distinct receipt can inform the reader at its own arrival. Never place
    # a link to a later result on the earlier diagnosis or the pending request.
    sources = {item["call"] for item in pairs if item["receipt"]["code"] == "columns"}
    if not sources:
        return []
    view = tool_checklist.inspect(raw)
    snapshots = container_evidence.restrict(view.get("container_links", []), sources)
    for snapshot in snapshots:
        event = events[snapshot["call"] - 1]
        _require(event.get("response") == "verified" and event.get("tool") == "kubernetes_jq_query")
        _require(event["turn"] == snapshot["turn"] and event["visible_from"] == snapshot["visible_from"])
        facts = event.get("query_facts")
        _require(isinstance(facts, dict) and facts.get("stderr") is False)
        _require(holmes_io._same_json(facts.get("count"), snapshot["objects"]))
        for number in snapshot["for_calls"]:
            prior = events[number - 1]
            _require(prior.get("response") == "verified" and prior.get("tool") == "kubernetes_tabular_query")
            facts = prior.get("query_facts")
            _require(isinstance(facts, dict) and facts.get("stderr") is True)
            _require(prior["visible_from"] <= snapshot["turn"] and holmes_io._same_json(facts.get("count"), 0))
    return snapshots


def project(raw, replay):
    """Keep sent and received facts separate. Use archive numbers only as opaque local coordinates."""
    _require(replay.get("available") is True)
    events = replay["events"]
    messages = holmes_io.history(raw)
    order, notices = dispatch_comparison._freeze(messages, static_checks=True)
    checked = dispatch_comparison.audit(raw, static_checks=True)
    slots = {call["tool_call_id"]: i for i, call in enumerate(raw["tool_calls"], 1)}
    ids = [slots[cid] for cid, _, _ in order]
    _require(checked["requests"] == len(events) == len(ids) == len(set(ids)))
    for (_, turn, _), number in zip(order, ids, strict=True):
        event = events[number - 1]
        actual = [event.get(k) for k in ("call", "turn", "visible_from")]
        _require(holmes_io._same_json(actual, [number, turn, turn + 1]))
    paired = []
    for row in checked["rows"]:
        issued, call = row["issued"], row["call"]
        _, turn, position = order[issued - 1]
        _require(ids[issued - 1] == call and (turn, position) == (row["turn"], row["position"]))
        notice = notices.get(issued)
        early = None
        if notice is not None:
            _require(notice["category"] == row["before"] and notice["position"] == position)
            _require((notice["action"] == "preview") == row["preview"])
            prior = []
            for ref in notice["prior"]:
                _require(0 < ref < issued)
                previous = ids[ref - 1]
                _require(events[previous - 1]["visible_from"] <= turn)
                prior.append(previous)
            early = {k: notice[k] for k in ("category", "reason", "action", "advice")}
            early["prior"] = prior
        else:
            _require(row["before"] is None and row["after"])
        if row["after"]:
            _require(row["visible_from"] == turn + 1)
        _require((row["before"] == "query_static") == ("static_outcome" in row))
        if "static_outcome" in row:
            _require(row["static_reason"] == early["reason"])
        paired.append(
            {
                "call": call,
                "issued": issued,
                "position": position,
                "turn": turn,
                "visible_from": turn + 1,
                "before": early,
                "receipt": {"code": row["after"], "check": row.get("static_outcome")},
            }
        )
    _require({item["issued"] for item in paired if item["before"]} == notices.keys())
    _require(len({item["call"] for item in paired}) == len(paired))
    _attach_observations(messages, slots, events, paired)
    result = {"order": ids, "pairs": paired}
    if links := _container_links(raw, events, paired):
        result["container_links"] = links
    return result
