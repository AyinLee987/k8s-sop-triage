"""Check whether a detached, current-batch-only tool review can omit older turns.

The host keeps the complete history. A reviewer of this view cannot establish
the earliest mistake, business intent, or what was known in an omitted batch.
"""

from __future__ import annotations

from triage import decision_drift, drift_prompt, drift_self_review, holmes_io
from triage.dispatch_review import _require


def _question():
    q = drift_self_review.question(with_receipts=True)
    q["content"] = (
        "独立核对，仅检查最后一批工具动作。更早批次可能已省略。"
        "不要判断历史首错、业务意图或故障根因。\n" + q["content"]
    )
    return q


def _check(rows):
    """Return original local findings and cut indices, never approve a cut from a partial transcript."""
    through, issued = drift_prompt._checked_history(rows)
    starts = [i for i, m in enumerate(rows) if m["role"] == "assistant"]
    _require(starts and len(starts) == through)
    first, last = starts[0], starts[-1]
    _require(all(m["role"] in ("assistant", "tool") for m in rows[first:]))
    actions = decision_drift._completed_actions(rows, through)
    if any(a.get("prior") for a in actions):
        return actions, "prior_evidence", None
    if first == last:
        return actions, "intact", (first, last)

    # Never score from this shortened view. Re-run only the local checks to
    # reject history-sensitive findings, including different evidence timing.
    isolated = rows[:first] + rows[last:]
    turn, positions = drift_prompt._checked_history(isolated)
    _require(turn == 1)
    offset = len(issued) - len(positions)
    _require(offset > 0 and all(issued[key] == offset + pos for key, pos in positions.items()))
    _require({m["tool_call_id"] for m in rows[last + 1 :]} == positions.keys())
    relative = [
        {
            **a,
            "turn": a["turn"] - through + 1,
            "verified_from": a["verified_from"] - through + 1,
            "issued": a["issued"] - offset,
        }
        for a in actions
    ]
    if not holmes_io._same_json(relative, decision_drift._completed_actions(isolated, 1)):
        return actions, "changed", None
    return actions, "equivalent", (first, last)
