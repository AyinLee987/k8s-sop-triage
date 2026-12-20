"""Bind the earliest supported tool decisions to one local incident, after localization."""

from __future__ import annotations

from scripts import drift_followup
from triage import (
    decision_drift,
    drift_prompt,
    grading_feedback,
    holmes_io,
    query_arguments,
)
from triage.dispatch_review import _require


def _bind(history, archive, actions):
    # Never promote a later action (or only the surviving siblings) on a bad receipt.
    required = {n for item in actions for n in (item["issued"], *item.get("prior", ()))}
    requests, replies = holmes_io.completed_tools(history)
    slots = {row["tool_call_id"]: i for i, row in enumerate(archive, 1)}
    _require(len(requests) == len(slots) == len(archive) and slots.keys() == requests.keys())
    ids = list(requests)
    for n in required:
        _require(type(n) is int and 0 < n <= len(ids))
        key = ids[n - 1]
        _require(query_arguments.receipt_consistent(archive[slots[key] - 1], requests[key], replies[key]))
    drift_followup.bind(history, archive, {"rows": []}, additional=required)
    return [
        {
            "turn": item["turn"],
            "issued": item["issued"],
            "archive": slots[ids[item["issued"] - 1]],
            "kind": item["kind"],
            "verified_from": item["verified_from"],
            "verified_by": item["verified_by"],
            "note": drift_prompt._verified_text(item, earlier=True),
        }
        for item in actions
    ]


def first_tools(raw, entry):
    """Use only the publisher's freshly computed queue entry. None is not an empty result."""
    if entry["tools"] not in ("verified", "tool_only"):
        return None
    try:
        _require(not holmes_io.tool_history_problem(raw) and holmes_io.supported_tool_prompt(raw))
        _require(not grading_feedback.verified_assignment(raw))
        _require(not grading_feedback.FIELDS.intersection(raw.get("metadata") or {}))
        history = holmes_io.history(raw)
        _require(history and drift_prompt._clean(history) and drift_prompt._plain_replies(history))
        turns = sum(msg["role"] == "assistant" for msg in history)
        _require(holmes_io.replay_counts_match(raw, turns))
        report = decision_drift.locate(history, compacted=False)
        _require(report and report["turns"] == turns and report["last"] == "answer")
        actions = [item for item in decision_drift.first_verified(report) if item["issued"] is not None]
        if not actions:
            return []
        return _bind(history, raw["tool_calls"], actions)
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError, RecursionError):
        return None


def _addition(rows, entry, original):
    if not rows:
        return ""
    turn = rows[0]["turn"]
    if original:
        # Do not outrank an earlier hint, duplicate an existing batch, or
        # discard siblings just because one of the ties has an older hint.
        covered = {h["issued"] for h in entry["hints"] if h["turn"] == turn}
        if any(h["turn"] < turn for h in entry["hints"]) or all(row["issued"] in covered for row in rows):
            return ""
    lines = [
        f"## 先核对第 {turn} 轮的工具请求",
        "",
        "以下按留存记录中的发出轮次定位。同轮请求并列，不能据此认定误诊原因。",
        "",
    ]
    for row in rows:
        source = f"归档 #{row['archive']}"
        if row["verified_by"] == "reply":
            source += f"，第 {row['verified_from']} 轮可见回包"
        lines.append(f"- {row['note']}（{source}）")
    if entry["tools"] == "tool_only" and not original:
        lines.extend(["", "这里只核对工具记录，最终答复仍需人工确认。"])
    if original:
        lines.extend(["", "下方的“最早”只比较有工具提示的回包，按结果可见轮次排序。"])
    return "\n".join(lines) + "\n"


def overview(raw, entry, original):
    """Only enrich the single local overview. A failed check must not suppress it."""
    try:
        extra = _addition(first_tools(raw, entry), entry, original)
    except Exception:  # noqa: BLE001 - this optional local check cannot suppress the existing review
        return original
    if not extra:
        return original
    return extra + ("\n" + original if original else "")
