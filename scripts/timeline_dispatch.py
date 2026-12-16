"""Build a private local index of pending checks and later receipts. No grade lookup or raw text."""

from __future__ import annotations

from scripts import dispatch_comparison
from triage import holmes_io


def _require(ok):
    if not ok:
        raise ValueError("cannot reconcile dispatch timeline")


def project(raw, replay):
    """Keep sent and received facts separate. Use archive numbers only as opaque local coordinates."""
    _require(replay.get("available") is True)
    events = replay["events"]
    order, notices = dispatch_comparison._freeze(holmes_io.history(raw), static_checks=True)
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
    return {"order": ids, "pairs": paired}
