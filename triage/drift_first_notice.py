"""One optional tool notice from an original Holmes message prefix.

The caller owns episode identity, dispatch and de-duplication. No raw strings,
arguments, provider IDs, local edits or archived result objects are returned.
"""

from __future__ import annotations

from triage import decision_drift, decision_review, dispatch_review, drift_prompt
from triage.dispatch_review import _require

_DIAGNOSTICS = frozenset({"columns", "selector", "jq_index", "jq_iterate", "jq_syntax"})


def _snapshot(turn, phase, rows, current):
    return {
        "state": "first" if current else "prior",
        "turn": turn,
        "phase": phase,
        "items": [{"issued": i, "kind": k} for i, k in sorted(set(rows))],
    }


def _review(messages, compacted):
    _require(compacted is False and type(messages) is list and messages)
    ends = [i + 1 for i, m in enumerate(messages) if m["role"] == "assistant"]
    _require(ends)
    decision_drift._prefix(messages[: ends[-1]], compacted)
    if ends[-1] == len(messages):
        dispatch_review._inventory(messages)
        _require(drift_prompt._clean(messages) and drift_prompt._plain_replies(messages))
    else:
        drift_prompt._checked_history(messages)

    for turn, end in enumerate(ends, 1):
        # Only a draft can compete here. Checks based on older replies can
        # be present on the same step but belong to a different boundary.
        step = decision_drift.pending(messages[:end], compacted=False)
        _require(step and step["turn"] == turn)
        drafts = [
            (a["issued"], a["kind"])
            for a in decision_drift.actions(step)
            if a["issued"] is not None and a["turn"] == turn and decision_drift.locally_checkable(a)
        ]
        if drafts:
            return _snapshot(turn, "draft", drafts, end == len(messages))
        stop = ends[turn] - 1 if turn < len(ends) else len(messages)
        if stop == end:
            continue
        # The inventory check already established that this batch ended.
        # Only consider supported diagnostic cards, never arbitrary stderr.
        rows = [
            (item["issued"], item["diagnostic"])
            for item in decision_review._issues(messages[:stop], turn + 1)
            if item["diagnostic"] in _DIAGNOSTICS
        ]
        if rows:
            return _snapshot(turn, "reply", rows, stop == len(messages))
    return {"state": "quiet"}


def review(messages, *, compacted):
    """Call at draft or all-replies boundaries. A prior notice must not be sent again.

    Repeating an identical prefix repeats the same result. The host must
    not treat a regenerated draft as a new investigation. Unverified or
    quiet prefixes do not attest that the investigation is correct.
    """
    try:
        return _review(messages, compacted)
    except dispatch_review._INVALID:
        return {"state": "unverified"}
