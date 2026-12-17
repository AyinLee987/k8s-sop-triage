"""Verify one measured median against the sample printed in an unsigned answer.

This check needs no cluster state, prompts, archived tool outputs or grades.
Only a caller that has verified the full history can associate it with a turn.
The candidate is private text. Never substitute it into a provider message.
"""

from __future__ import annotations

from copy import deepcopy

from triage import (
    cart_claim,
    decision_context,
    decision_text,
    dispatch_review,
    holmes_io,
    reported_series,
    series_edit,
)


def _candidate(report):
    matches = []
    for index, root in enumerate(report["root_causes"]):
        item = reported_series._item(index, root)
        if item and (edit := series_edit._draft(root, item)):
            matches.append((index, root, item, edit))
    if len(matches) != 1:
        return None
    index, root, item, edit = matches[0]
    claims = {c["field"]: c for c in item["claims"]}
    if "cause" in claims and not claims["cause"]["approximate"]:
        # A one-field change would leave a second, equally exact statement.
        return None
    measured = claims["explains"]
    old = root["explains"]
    replacement = edit["replacement"]
    revised = deepcopy(report)
    revised["root_causes"][index]["explains"] = old[: edit["start"]] + replacement + old[edit["end"] :]
    summary = {
        "field": edit["field"],
        "basis": edit["basis"],
        "count": item["count"],
        "rank": item["count"] // 2 + 1,
        "reported_ms": measured["reported_ms"],
        "median_ms": item["median_ms"],
        "approximate_cause": "cause" in claims,
    }
    return index, revised, summary


def preview(pending):
    """Return the exact byte span and arithmetic, with the private text excluded from repr."""
    try:
        if not cart_claim._pending_answer(pending):
            return None
        frozen = deepcopy(pending)
        original = cart_claim._report(frozen)
        if not original or not (change := _candidate(original)):
            return None
        index, revised, summary = change
        content = frozen["content"]
        preamble = decision_context._preamble(content)
        candidate, span = decision_text._change(content, original, revised, index)
        checked = cart_claim._report({"role": "assistant", "content": candidate})
        if not (
            holmes_io._same_json(checked, revised)
            and decision_context._preamble(candidate) == preamble
            and holmes_io._same_json(frozen, pending)
        ):
            return None
        return decision_text.TextPreview(
            {
                "version": 1,
                "state": "review_only",
                "span": span,
                "has_preamble": bool(preamble.strip()),
                **summary,
            },
            candidate,
        )
    except dispatch_review._INVALID:
        return None


def check(pending, turn):
    """For validated decision observers. Do not retain the proposed text."""
    if type(turn) is int and turn > 0 and (change := preview(pending)):
        return {"turn": turn, **change.summary}
    return None
