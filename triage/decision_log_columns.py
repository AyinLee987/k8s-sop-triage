"""Check explicit log table requirements against the latest batch.

The host supplies the column contract independently of the draft. Do not
interpret free text, infer the writer's intent or equate log lines with
completed requests. No evaluation of user filter expressions.
"""

from __future__ import annotations

from collections import Counter

from triage import decision_log_citations as citations
from triage import drift_prompt


def _label(text):
    return type(text) is str and 0 < len(text) <= 2048 and text.isprintable() and text == text.strip()


def _columns(contract, draft):
    if type(contract) is not dict or set(contract) != {"namespace", "start_time", "end_time", "columns"}:
        return None
    if not all(_label(contract[k]) for k in ("namespace", "start_time", "end_time")):
        return None
    columns = contract["columns"]
    # Only called after the same first table has passed the citation parser.
    headers = draft.splitlines()[0][1:-1].split("|")[1:]
    if type(columns) is not list or len(columns) != len(headers):
        return None
    known = set()
    for col, raw in zip(columns, headers, strict=True):
        if type(col) is not dict or set(col) != {"headers", "filter", "stage"}:
            return None
        labels = col["headers"]
        if (
            type(labels) is not list
            or not 1 <= len(labels) <= 8
            or not all(_label(s) and "|" not in s for s in labels)
            or len(set(labels)) != len(labels)
            or not known.isdisjoint(labels)
            or raw.strip() not in labels
            or not _label(col["filter"])
            or type(col["stage"]) is not str
            or col["stage"] not in ("matched", "available")
        ):
            return None
        known.update(labels)
    return columns


def _supports_row(row, columns, sources, filters, expected):
    # Equal totals corroborate a sibling's scope, never the author's
    # choice of stage. Require an exact value on its specified query.
    distinct = False
    for pos, value in row:
        n = pos["issued"]
        if n not in sources or sources[n][0] != expected:
            return False
        counts = sources[n][1]
        if counts["matched"] != counts["available"]:
            distinct = True
        elif value != counts["available"] or filters[n] != columns[pos["column"] - 2]["filter"]:
            return False
    return distinct


def review(history, draft, contract):
    """Check cited count stages only. No verdict on omitted Pods or later prose.

    Use DriftObserver.log_column_checks for an ongoing investigation. A checked
    table may still have unverified rows. A different filter precludes comparing
    its counts with the requested column, even when the numbers coincide.
    A 'both' stage matches either requested count numerically. It does
    not establish which counter the writer consulted.
    """
    turn, _ = drift_prompt._checked_history(history)
    skipped = {"through_turn": turn, "state": "not_checked"}
    rows = citations._parse(draft)
    if not rows:
        return {**skipped, "reason": "format"}
    columns = _columns(contract, draft)
    if not columns:
        return {**skipped, "reason": "contract"}

    sources = {}
    filters = {}
    for n, scope, pattern, counts in citations._evidence(history, turn, allow_equal=True):
        sources[n] = scope, counts
        filters[n] = pattern
    requested = tuple(contract[k] for k in ("namespace", "start_time", "end_time"))
    pods = Counter(pod for pod, _ in rows)
    valid, unknown = [], []
    for pod, row in rows:
        if pods[pod] != 1 or not _supports_row(row, columns, sources, filters, (pod, *requested)):
            unknown.append(row[0][0]["line"])
        else:
            valid.append((pod, row))
    if not valid:
        return {**skipped, "reason": "rows", "unverified_rows": unknown}

    cells = citations._compare(valid, sources)["cells"]
    for cell in cells:
        column = columns[cell["column"] - 2]
        target = column["stage"]
        if filters[cell["issued"]] != column["filter"]:
            check = "different_filter"
        elif cell["stage"] == "neither":
            check = "other_value"
        elif cell["stage"] in (target, "both"):
            check = "as_requested"
        else:
            check = "other_stage"
        cell.update(requested=target, check=check)
    return {"through_turn": turn, "state": "checked", "cells": cells, "unverified_rows": unknown}
