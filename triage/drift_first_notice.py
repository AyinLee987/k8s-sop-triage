"""One optional tool notice from an original Holmes message prefix.

The caller owns episode identity, dispatch and de-duplication. No raw strings,
arguments, provider IDs, local edits or archived result objects are returned.
"""

from __future__ import annotations

from copy import deepcopy

from triage import (
    cart_stream,
    decision_drift,
    decision_review,
    dispatch_review,
    drift_prompt,
)
from triage.dispatch_review import _require

_DIAGNOSTICS = frozenset({"columns", "selector", "jq_index", "jq_iterate", "jq_syntax"})


def _snapshot(turn, phase, rows, current):
    return {
        "state": "first" if current else "prior",
        "turn": turn,
        "phase": phase,
        "items": [{"issued": i, "kind": k} for i, k in sorted(set(rows))],
    }


def _boundaries(messages, compacted):
    _require(compacted is False and type(messages) is list and messages)
    ends = [i + 1 for i, m in enumerate(messages) if m["role"] == "assistant"]
    _require(ends)
    decision_drift._prefix(messages[: ends[-1]], compacted)
    if ends[-1] == len(messages):
        dispatch_review._inventory(messages)
        _require(drift_prompt._clean(messages) and drift_prompt._plain_replies(messages))
    else:
        drift_prompt._checked_history(messages)

    return ends


def _scan(messages, ends, after):
    for turn, end in enumerate(ends, 1):
        if end > after:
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
        if stop == end or stop <= after:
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
        return _scan(messages, _boundaries(messages, compacted), 0)
    except dispatch_review._INVALID:
        return {"state": "unverified"}


class Cursor:
    """One per investigation, used synchronously with complete original prefixes.

    A missed boundary is processed in order on the next call. It may establish
    a prior notice but never a new one for the current choice. Use review()
    for independent prefixes, edited histories or replays from the beginning.
    """

    def __init__(self):
        self._length = 0
        self._digest = None
        self._counts = ()
        self._notice = None

    def review(self, messages, *, compacted):
        """Only 'first' requests attention. Failed reads never advance the cursor."""
        try:
            ends = _boundaries(messages, compacted)
            if self._length:
                _require(len(messages) >= self._length)
                _require(cart_stream._digest(messages[: self._length]) == self._digest)
                _require(all(messages[i].get("token_count") == n for i, n in self._counts))
            # Validate the entire new boundary even after a decision is locked.
            # An identical prefix must not trigger another interruption.
            if self._notice is None:
                result = _scan(messages, ends, self._length)
            else:
                result = deepcopy(self._notice)
            digest = cart_stream._digest(messages)
            counters = tuple((i, m["token_count"]) for i, m in enumerate(messages) if "token_count" in m)
            if self._notice is None and result["state"] in ("first", "prior"):
                self._notice = {**deepcopy(result), "state": "prior"}
            self._digest = digest
            self._length = len(messages)
            self._counts = counters
            return result
        except dispatch_review._INVALID:
            return {"state": "unverified"}
