"""Count the effect of omitted selectors on pending jq batches in FL learning histories.

Visit messages once in issue order. The modified branch only sees the replies
that have already arrived. No later tool call, archive or score is consulted.
No proposed expression, source identifier or message is written out.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from copy import deepcopy
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import (
    dispatch_draft,
    dispatch_review,
    holmes_io,
    query_review,
    tool_evidence,
)

_TOOL = "kubernetes_jq_query"
_SELECTORS = ("field_selector", "label_selector")
_ARMS = ("original", "past", "pending", "both")


def _require(ok):
    if not ok:
        raise ValueError("unverified issue-time comparison")


def _omit(message, counts):
    """Decide eligibility from this unsent batch alone."""
    copied = deepcopy(message)
    relevant = False
    for req in copied.get("tool_calls") or ():
        fn = req["function"]
        if fn["name"] != _TOOL:
            continue
        params = query_review._object(fn["arguments"])
        if not params or params.get("kind") not in ("services", "endpointslices"):
            continue
        relevant = True
        counts["queries"] += 1
        omit = {key for key in _SELECTORS if key in params and params[key] is None}
        if omit:
            revised = {k: v for k, v in params.items() if k not in omit}
            _require(tool_evidence.parameters_match(_TOOL, params, revised))
            fn["arguments"] = json.dumps(revised, allow_nan=False)
            counts["compacted"] += 1
    return copied, relevant


def _decide(prefix, static, counts):
    review = dispatch_review.plan(prefix, static_checks=static)
    _require(review.state == "ready")
    draft = dispatch_draft.prepare(prefix, static_checks=static, projections_only=True)
    _require(draft.state in ("unchanged", "held", "ready"))
    counts["batches"] += 1
    counts["notices"] += len(review.items)
    counts["verify"] += sum(n.params is None for n in review.items)
    counts["preview"] += sum(n.params is not None for n in review.items)
    counts["projection_edits"] += len(draft.positions)
    counts["held"] += draft.state == "held"
    edits = {}
    for position in draft.positions:
        fn = prefix[-1]["tool_calls"][position - 1]["function"]
        revised = draft.message["tool_calls"][position - 1]["function"]
        name = fn["name"]
        field = "jq_expr" if name == _TOOL else "columns"
        old, new = (holmes_io.parse_object(f["arguments"]) for f in (fn, revised))
        _require(field in old and old[field] != new[field])
        _require(holmes_io._same_json({**old, field: new[field]}, new))
        edits[position] = new[field]
    return review.summary(), draft.summary(), edits


def _run(messages, counts, modes):
    past, compact = [], []
    for message in messages:
        other, eligible = message, False
        if message["role"] == "assistant":
            other, eligible = _omit(message, counts)
        if eligible:
            for mode, arms in modes.items():
                for arm, prior, current in (
                    ("original", past, message),
                    ("past", compact, message),
                    ("pending", past, other),
                    ("both", compact, other),
                ):
                    stats = arms[arm]
                    review, draft, edits = _decide([*prior, current], mode == "static", stats)
                    if arm == "original":
                        original = (review, draft, edits)
                    else:
                        old, state, values = original
                        stats["changed_reviews"] += not holmes_io._same_json(review, old)
                        stats["changed_drafts"] += not holmes_io._same_json(draft, state) or edits != values
        past.append(message)
        compact.append(other)


def _modes():
    return {key: {a: Counter() for a in _ARMS} for key in ("history", "static")}


def audit():
    paths = trajectory_cost.sources(trajectory_cost.DEFAULT)
    _require(tuple(p.name for p in paths) == trajectory_cost.FILES)
    counts, modes = Counter(), _modes()
    for path in paths:
        _run(holmes_io.evidence_history(holmes_io.read_response(path)), counts, modes)
        counts["investigations"] += 1
    return {"version": 1, "counts": counts, **modes}


def main():
    try:
        report = audit()
    except Exception:  # noqa: BLE001 - private arguments and filenames
        raise SystemExit("Could not verify pending selector comparisons.") from None
    print(json.dumps(report, allow_nan=False, sort_keys=True))


if __name__ == "__main__":
    main()
