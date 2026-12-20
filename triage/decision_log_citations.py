"""Compare explicit Pod-table citations to the current batch only.

The host supplies a draft, not a verified assistant message. A numeric match
establishes neither column semantics nor the provenance of that draft.
"""

from __future__ import annotations

import re

from triage import decision_log_limits, drift_prompt, query_review, tool_coach
from triage.dispatch_review import _require

_NUMBER = r"(?:0|[1-9][0-9]{0,14}|[1-9][0-9]{0,2}(?:,[0-9]{3}){1,4})"
_CELL = re.compile(rf" *({_NUMBER}) *(?:（(#[1-9][0-9]{{0,8}})）|\((#[1-9][0-9]{{0,8}})\)) *")


def _parse(draft):
    """First table at offset zero, 2–8 numeric columns, no inline Markdown."""
    if type(draft) is not str or len(draft) > 65536:
        return
    lines = []
    offset = 0
    for raw in draft.splitlines(keepends=True):
        text = raw.removesuffix("\n").removesuffix("\r")
        if not text.strip(" "):
            break
        if (
            len(lines) >= 52
            or len(text) > 2048
            or not text.startswith("|")
            or not text.endswith("|")
            or not text.isprintable()
            or raw[len(text) :] not in ("", "\n", "\r\n")
        ):
            return
        lines.append((offset, text[1:-1].split("|")))
        offset += len(raw)
    if len(lines) < 3:
        return
    headers = lines[0][1]
    if (
        not 3 <= len(headers) <= 9
        or headers[0].strip() != "Pod"
        or any(not k.strip() or any(x in k for x in ("\\", "`", "<", ">")) for k in headers)
        or any(len(parts) != len(headers) for _, parts in lines)
        or any(not re.fullmatch(r" *:?-{3,}:? *", part) for part in lines[1][1])
    ):
        return
    seen = set()
    rows = []
    for line, (offset, parts) in enumerate(lines[2:], 3):
        pod = parts[0].strip()
        if not re.fullmatch("[a-z0-9-]{1,253}", pod):
            return
        start = offset + len(parts[0]) + 2
        row = []
        for column, text in enumerate(parts[1:], 2):
            if not (match := _CELL.fullmatch(text)):
                return
            ref = 2 if match[2] else 3
            issued = int(match[ref][1:])
            if issued in seen:
                return
            seen.add(issued)
            position = {
                "line": line,
                "column": column,
                "issued": issued,
                "number_span": [start + i for i in match.span(1)],
                "citation_span": [start + i for i in match.span(ref)],
            }
            row.append((position, int(match[1].replace(",", ""))))
            start += len(text) + 1
        rows.append((pod, row))
    return rows


def _evidence(history, turn, *, allow_equal=False):
    for pos, req, reply in tool_coach._arrivals(history):
        _require(pos["turn"] == turn)
        counts = decision_log_limits._counts(req, reply, allow_equal=allow_equal)
        if counts:
            args = query_review._object(req["function"]["arguments"])
            scope = tuple(args[k] for k in ("pod_name", "namespace", "start_time", "end_time"))
            yield pos["issued"], scope, args["filter"], counts


def _sources(history, turn):
    return {n: (scope, counts) for n, scope, _, counts in _evidence(history, turn)}


def _compare(rows, sources):
    cells, unverified = [], []
    for pod, row in rows:
        references = [position["issued"] for position, _ in row]
        scopes = {sources[n][0] for n in references if n in sources}
        if len(scopes) != 1 or next(iter(scopes))[0] != pod or any(n not in sources for n in references):
            unverified.append(row[0][0]["line"])
            continue
        for position, number in row:
            counts = sources[position["issued"]][1]
            matched, available = counts["matched"], counts["available"]
            if matched == available == number:
                stage = "both"
            else:
                stage = "matched" if number == matched else "available" if number == available else "neither"
            cells.append({**position, "stage": stage, "matched": matched, "available": available})
    return {"cells": cells, "unverified_rows": unverified}


def review(history, draft):
    """Offline comparison for a trusted, full, uncompacted prefix only.

    Use DriftObserver.log_citation_checks for a live, continuous investigation.
    Lines and table columns start at 1. Unicode spans are zero-based, half-open.
    """
    turn, _ = drift_prompt._checked_history(history)
    if not (rows := _parse(draft)):
        return {"through_turn": turn, "state": "not_checked", "reason": "format"}
    result = _compare(rows, _sources(history, turn))
    return {"through_turn": turn, "state": "checked", **result}
