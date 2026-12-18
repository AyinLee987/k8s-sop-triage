"""Measure explicitly selected, non-default edits separately from the automatic candidates."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import log_dispatch_coverage as audit

from triage import (
    dispatch_budget,
    dispatch_draft,
    dispatch_review,
    holmes_io,
    log_arguments,
)

_OPTIONS = {
    "literal_end_time": ("open_end", dispatch_draft.preview_open_log_end),
    "invalid_json": ("lookback_filter", dispatch_draft.preview_lookback_filter),
}


def _require(ok):
    if not ok:
        raise ValueError("inconsistent optional preview")


def _details(prefix, row, original):
    """Keep separate decisions distinct from the original single-edit eligibility."""
    if row["choice"] == "open_end":
        params = holmes_io.parse_object(original)
        return {
            "literal": [
                k for k in ("filter", "exclude_filter") if params.get(k) == "null"
            ]
        }
    pos = row["position"]
    draft = dispatch_draft.preview_lookback_pair(prefix, position=pos)
    if draft.state != "ready":
        _require(draft == dispatch_draft.Draft("held"))
        return {}
    _require(row["state"] == "held" and draft.positions == (pos,))
    problem = log_arguments.lookback_pair(original)
    args = draft.message["tool_calls"][pos - 1]["function"]["arguments"]
    dispatch_draft._verify_delta(prefix[-1], draft.message, {pos: args})
    _require(
        problem
        and holmes_io._same_json(
            holmes_io.parse_object(args), {**problem.params, "end_time": None}
        )
    )
    return {"pair": problem.key}


def _freeze(messages, *, details=False):
    """Process each pending prefix without the archive, later replies or outcome labels."""
    issued = 0
    for end, message in enumerate(messages, 1):
        if message["role"] != "assistant" or not message.get("tool_calls"):
            continue
        prefix = messages[:end]
        review = dispatch_review.plan(prefix, static_checks=True)
        size = len(message["tool_calls"])
        _require(review.state == "ready" and review.batch_size == size)
        for item in review.items:
            hint = item.summary
            option = _OPTIONS.get(hint["reason"])
            if not option:
                continue
            choice, select = option
            pos = hint["position"]
            _require(
                type(pos) is int and 1 <= pos <= size and hint["issued"] == issued + pos
            )
            fn = message["tool_calls"][pos - 1]["function"]
            _require(
                fn["name"] == "fetch_pod_logs"
                and hint["action"] == "verify"
                and item.params is None
            )
            original = fn["arguments"]
            generic = dispatch_draft.prepare(prefix, static_checks=True)
            _require(pos not in generic.positions)
            draft = select(prefix, position=pos)
            row = {
                "turn": review.turn,
                "issued": hint["issued"],
                "position": pos,
                "batch": review.batch_size,
                "choice": choice,
                "state": draft.state,
            }
            changed = None
            if draft.state == "ready":
                _require(draft.positions == (pos,))
                changed = draft.message["tool_calls"][pos - 1]["function"]["arguments"]
                dispatch_draft._verify_delta(message, draft.message, {pos: changed})
                if choice == "open_end":
                    before, after = map(holmes_io.parse_object, (original, changed))
                    _require(
                        before["end_time"] == "null"
                        and holmes_io._same_json(after, {**before, "end_time": None})
                    )
                else:
                    problem = log_arguments.lookback_filter(original)
                    _require(
                        problem
                        and changed == problem.quoted
                        and len(changed) == len(original) + 2
                    )
                    _require(
                        not log_arguments.diagnose(original)
                        and dispatch_budget.observe(prefix).state == "none"
                    )
                    row["field"] = problem.key
            else:
                _require(draft == dispatch_draft.Draft("held"))
            if details:
                row.update(_details(prefix, row, original))
            yield row, original, changed
        issued += size


def _cases(*, details=False):
    groups = {
        "pilots": (audit.pilots._tools(body) for _, body in audit.pilots._verified()),
        "learning_and_incident": audit.archive._records(),
    }
    for name, records in groups.items():
        for number, (messages, calls) in enumerate(records, 1):
            pending = list(_freeze(messages, details=details))
            receipts = {r["issued"]: r for r in audit._trace(messages, calls)}
            for row, original, changed in pending:
                receipt = receipts[row["issued"]]
                expected = (
                    "time" if row["choice"] == "open_end" else "invalid_arguments"
                )
                _require(
                    receipt["issue"] == expected and receipt["turn"] == row["turn"]
                )
                _require(
                    receipt["static_action"] == "verify"
                    and receipt["static"] == "match"
                )
                yield {"source": name, "trace": number, **row}, original, changed


def run():
    rows = [row for row, _, _ in _cases()]
    counts = {
        name: dict(Counter(r["state"] for r in rows if r["choice"] == name))
        for name, _ in _OPTIONS.values()
    }
    _require(
        counts
        == {
            "open_end": {"ready": 25, "held": 16},
            "lookback_filter": {"ready": 2, "held": 4},
        }
    )
    _require(len({(r["source"], r["trace"], r["issued"]) for r in rows}) == len(rows))
    return {"version": 1, "dispatched": 0, "counts": counts, "requests": rows}


if __name__ == "__main__":
    try:
        print(json.dumps(run(), sort_keys=True))
    except (OSError, *audit.pilots._INVALID):
        sys.exit("Could not verify the optional log previews.")
