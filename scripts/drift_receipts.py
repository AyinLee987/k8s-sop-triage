"""Rebuild diagnostic evidence from independent batches, without relying on the final join."""

from __future__ import annotations

from collections import defaultdict

from scripts.dispatch_review import _require
from triage import (
    decision_recovery,
    decision_review,
    endpoint_progress,
    endpoint_retry,
    holmes_io,
    query_review,
    tool_coach,
    tool_retry_context,
)


def _best(pages):
    """Independently rank all candidates and retain same-field ties in send order."""
    ordered = sorted(pages, key=lambda p: (len(p["missing"]), p["visible_from"], p["issued"]))
    winner = ordered[0]
    same = [p for p in ordered if all(p[k] == winner[k] for k in ("visible_from", "fields", "missing"))]
    return {
        "state": "partial" if winner["missing"] else "full",
        "issued": [p["issued"] for p in same],
        "pages": [{"issued": p["issued"], **p["facts"]} for p in same],
        "visible_from": winner["visible_from"],
        "fields": winner["fields"],
        "missing": winner["missing"],
    }


def _endpoints(history, batch, errors, turn):
    if not any(req["function"]["name"] == endpoint_retry._TOOL for _, req, _ in batch.values()):
        return
    for group in endpoint_progress.at_decision(history):
        for page in group["pages"]:
            n = page["issued"]
            if n not in batch:
                continue
            sent = batch[n][0]
            _require(page["turn"] == sent and page["visible_from"] == turn)
            for origin in group["errors"]:
                number = origin["issued"]
                if number in errors and errors[number]["visible_from"] <= sent:
                    yield (
                        number,
                        {
                            "issued": n,
                            "visible_from": turn,
                            "fields": page["fields"],
                            "missing": page["missing"],
                            "facts": {"ready_label": page["ready_label"]},
                        },
                    )


def _logs(batch, fixed, turn):
    # Only a correction established by a previously visible diagnostic can match.
    for n, (sent, req, reply) in batch.items():
        fn = req["function"]
        if fn["name"] != "fetch_pod_logs" or not tool_retry_context._plain(req, reply):
            continue
        params = query_review._object(fn["arguments"])
        origins = [
            k
            for k, (visible, args) in fixed.items()
            if visible <= sent and holmes_io._same_json(params, args)
        ]
        if origins and (facts := decision_recovery._log_page(params, reply)):
            for number in origins:
                yield (
                    number,
                    {
                        "issued": n,
                        "visible_from": turn,
                        "fields": ["logs"],
                        "missing": [],
                        "facts": facts,
                    },
                )


def filter_updates(report, turn):
    """Project the frozen full timeline onto the latest batch, never an earlier one."""
    result = []
    for item in report.get("filter_checks", ()):
        n = item["issued"]
        if item["visible_from"] == turn:
            result.append(
                {
                    "source": n,
                    "state": "origin",
                    **{
                        k: item[k]
                        for k in (
                            "turn",
                            "issued",
                            "visible_from",
                            "total",
                            "matched",
                            "excluded",
                            "multiple_containers",
                        )
                    },
                }
            )
        for action in item["later"]:
            if (page := action.get("page")) and page["visible_from"] == turn:
                result.append({"source": n, **{k: v for k, v in action.items() if k != "page"}, **page})
    return result


def check(messages, report):
    """Called only after pending() has confirmed each complete decision boundary.

    Reuse the evidence parsers, but derive issuance, arrival, the set of new
    pages and the winning proof independently of decision_recovery.collect().
    """
    pending, batch, errors, fixed = {}, {}, {}, {}
    candidates = defaultdict(list)
    turn = count = 0
    for i, msg in enumerate(messages):
        if msg["role"] == "tool":
            n, sent, req = pending.pop(msg["tool_call_id"])
            batch[n] = (sent, req, msg)
        elif msg["role"] == "assistant":
            _require(not pending)
            turn += 1
            history = messages[:i]
            if batch:
                for source, page in _endpoints(history, batch, errors, turn):
                    candidates[source].append(page)
                for source, page in _logs(batch, fixed, turn):
                    candidates[source].append(page)
                # Admit this batch's new errors only AFTER considering all of its pages.
                for item in decision_review._issues(history, turn):
                    diagnostic = item["diagnostic"]
                    if diagnostic == "literal_filter":
                        continue
                    n = item["issued"]
                    _require(n in batch and n not in errors)
                    sent, req, reply = batch[n]
                    pos = {"issued": n, "turn": sent, "visible_from": turn}
                    errors[n] = {**pos, "kind": diagnostic}
                    if diagnostic == "log_unquoted" and tool_retry_context._plain(req, reply):
                        advice = tool_coach._log(pos, req, reply)
                        _require(advice is not None and advice.summary["code"] == diagnostic)
                        fixed[n] = turn, advice.params
                batch.clear()
            for req in msg.get("tool_calls") or ():
                count += 1
                pending[req["id"]] = (count, turn, req)

    for n, pages in candidates.items():
        errors[n]["followup"] = _best(pages)
    rows = list(errors.values())
    first = [row for row in rows if row["visible_from"] == rows[0]["visible_from"]]
    _require(holmes_io._same_json([turn, count], [report["turns"], report["calls"]]))
    _require(holmes_io._same_json(rows, report["errors"]))
    _require(holmes_io._same_json(first, report["first_error"]))
