"""Hold the submitted decision fixed and audit which visible evidence the check needs.

Read the pinned learning cohort only. Withholding an observation tests a
detector, not the effect of changing the investigation on a model. Never
dispatch an expression, publish a request identifier or read a saved grade.
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import dispatch_comparison, redecision
from triage import (
    cart_claim,
    decision_drift,
    decision_review,
    decision_scope,
    holmes_io,
    reported_series,
)
from triage.redecision import require


def _find(step, target, *, standalone=False):
    if step is None:
        return "invalid"
    matches = [
        e
        for e in step["events"]
        if e["issued"] is None and (e["field"], e["kind"]) == (target["field"], target["kind"])
    ]
    if not matches:
        return "absent"
    require(len(matches) == 1)
    # The standalone report does not have its original turn number.
    comparable = {**matches[0], "turn": target["turn"]} if standalone else matches[0]
    return "same" if holmes_io._same_json(comparable, target) else "changed"


def _without(messages, issued, hidden=(), *, hide_prompt=False):
    """Leave IDs, request arguments, the final message and batch boundaries untouched."""
    result = []
    for m in messages:
        mask = (m["role"] == "tool" and issued[m["tool_call_id"]] in hidden) or (
            hide_prompt and m["role"] in {"user", "developer", "system"}
        )
        result.append({**m, "content": "[withheld]"} if mask else m)
    return result


def _literal_counts(history, answer, event):
    """An upper bound for finding an entire list verbatim in a single visible message.

    Count matching ASCII integer tokens anywhere, even in irrelevant text.
    No time alignment, semantic, or request identity support follows.
    """
    report = cart_claim._report(answer)
    row = report["root_causes"][int(event["basis"].split(".")[1])]
    _, values = reported_series._series(row["evidence"], preserve_order=True)
    require(len(values) == event["count"])
    expected = Counter(map(str, values))
    best = Counter()
    for m in history:
        role = m["role"]
        if role not in ("tool", "assistant"):
            continue
        hits = Counter(t for t in re.findall("[0-9]+", m.get("content") or "") if t in expected)
        best[role] = max(best[role], sum((hits & expected).values()))
    return {"listed": len(values), "tool_max": best["tool"], "assistant_max": best["assistant"]}


def _support(history, answer, target):
    """Retrospective test of a FIXED final claim. This never dates the claim itself."""
    reference = decision_scope.review(history[:-1], answer)
    require(reference and reference["field"] == target["field"])
    source = reference["source"]
    require([source["issued"]] == target["prior"] and source["visible_from"] == target["source_visible"])
    same, other = [], []
    turn = 0
    for i, m in enumerate(history):
        if m["role"] != "assistant":
            continue
        turn += 1
        if check := decision_scope.review(history[:i], answer):
            require(check["turn"] == turn)
            if check["field"] != target["field"]:
                continue
            if holmes_io._same_json(check["source"], source) and holmes_io._same_json(
                check["measurement"], reference["measurement"]
            ):
                same.append(turn)
            else:
                other.append(turn)
    require(turn == target["turn"] and same and same[-1] == turn and same[0] >= target["source_visible"])
    return {"same_source_turns": same, "other_source_turns": other}


def experiment(messages, target):
    """The caller first freezes the actual final event on the complete investigation."""
    answer = decision_review._unsigned_message(messages[-1])
    require(answer and not answer.get("tool_calls") and target["issued"] is None)
    calls = [c["id"] for msg in messages[:-1] for c in msg.get("tool_calls") or []]
    issued = {cid: n for n, cid in enumerate(calls, 1)}
    require(len(issued) == len(calls))
    numbers = set(issued.values())

    def verdict(records, *, standalone=False):
        return _find(decision_drift.pending(records, compacted=False), target, standalone=standalone)

    require(verdict(messages) == "same")
    results = Counter()
    changes = []
    for n in sorted(numbers):
        state = verdict(_without(messages, issued, {n}))
        results[state] += 1
        if state != "same":
            changes.append({"issued": n, "state": state})
    kept = set(target["prior"])
    require(kept <= numbers)
    turns = [m for m in messages if m["role"] == "assistant"]
    require(len(turns) == target["turn"])
    out = {
        "turn": target["turn"],
        "field": target["field"],
        "kind": target["kind"],
        "public_text_before": [i for i, m in enumerate(turns[:-1], 1) if (m.get("content") or "").strip()],
        "single_masks": dict(results),
        "changes": changes,
        "answer_alone": verdict([answer], standalone=True),
        "prompt_and_answer": verdict(
            [m for m in messages if m["role"] in ("user", "system", "developer")] + [answer], standalone=True
        ),
        "no_tool_text": verdict(_without(messages, issued, numbers)),
        "no_prompt_text": verdict(_without(messages, issued, hide_prompt=True)),
        "only_cited_tool_text": verdict(_without(messages, issued, numbers - kept)) if kept else None,
    }
    if target["kind"] == "scope_conflict":
        out.update(_support(messages, answer, target))
    else:
        require(target["kind"] == "median_conflict")
        out["literal_tokens"] = _literal_counts(messages[:-1], answer, target)
    return out


def collect():
    total = 0
    checks = []
    for label, h, archive in redecision.histories():
        step = decision_drift.pending(h, compacted=False)
        require(step is not None)
        total += 1
        for event in step["events"]:
            if event["issued"] is not None:
                continue
            order, _ = dispatch_comparison._freeze(h, static_checks=True)
            indices = {c["tool_call_id"]: i for i, c in enumerate(archive, 1)}
            require(len(order) == len(indices) == len(archive))
            dispatch_comparison._check_originals(
                {"messages": h, "tool_calls": archive, "result": h[-1]["content"]},
                h,
                indices,
                order,
                event["prior"],
            )
            checks.append({"run": label, **experiment(h, event)})
    return {"runs": total, "checks": checks}


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), allow_nan=False, sort_keys=True))
    except Exception:  # noqa: BLE001 - avoid publishing trace contents on a failed check
        raise SystemExit("Could not verify the frozen report evidence.") from None
