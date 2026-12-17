"""Measure when a tool preview, a monitor mismatch and an answer preview meet.

A changed tool request censors that entire batch of receipts and the rest of
the original path. No replacement requests, model calls, score or text output.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from itertools import accumulate
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_correction_audit, monitor_log_audit, trajectory_cost
from triage import (
    decision_previews,
    dispatch_review,
    grading_feedback,
    holmes_io,
    monitor_log_scope,
)

_require = dispatch_review._require


def _log_turn(messages):
    counts = Counter()
    rows = log_correction_audit._freeze(messages, counts)
    offered = [issued for issued, group in rows if group in ("singleton", "with_peer")]
    if not offered:
        return None
    _require(len(offered) == 1)
    end = accumulate(len(m["tool_calls"]) for m in messages if m["role"] == "assistant" and m.get("tool_calls"))
    return next(turn for turn, last in enumerate(end, 1) if last >= offered[0])


def _read(record):
    _require(not grading_feedback.FIELDS.intersection(record))
    _require(type(record.get("num_compactions", 0)) is int and not record.get("num_compactions"))
    history = holmes_io.evidence_history(record)
    _require(history and holmes_io.terminal_problem(record, record.get("result")) is None)
    _require(monitor_log_scope._summary(history[:-1]))
    timeline = monitor_log_audit._timeline(iter(history[:-1]))
    previews = decision_previews.inspect(history, prompt=record.get("prompt"), scope="fields")
    _require(previews and previews["last"] == "answer" and previews["turns"] == len(timeline) + 1)
    field = previews["tool"]
    answer = previews["answer"]
    if answer:
        _require(answer["turn"] == len(timeline) + 1)
    return _summarize(timeline, field["turn"] if field else None, _log_turn(history), bool(answer))


def _summarize(timeline, field, log, answer):
    _require(bool(timeline) and type(answer) is bool)
    choices = [t for t in (field, log) if t is not None]
    _require(all(type(t) is int and 1 <= t <= len(timeline) for t in choices))
    _require(len(set(choices)) == len(choices))
    cut = min(choices, default=len(timeline) + 1)
    active = [i for i, note in enumerate(timeline, 1) if note]
    first = min(active, default=None)
    # Notification before a tool precedes its own replies. A completed-batch
    # review precedes any later tool selection, including the final answer.
    first_scope = first is not None and first < cut
    counts = Counter(
        first_only_scope=int(first_scope),
        first_only_field=int(not first_scope and bool(choices) and cut == field),
        first_only_log=int(not first_scope and bool(choices) and cut == log),
        first_only_answer=int(not first_scope and not choices and answer),
        eligible_scope_active=int(cut > 1 and bool(timeline[cut - 2])),
        final_scope_only=int(bool(timeline[-1]) and not choices and not answer),
        scope_before_edit=0,
        scope_same_batch=0,
        scope_later=0,
        investigations=1,
        batches=len(timeline),
        field=int(bool(field)),
        log=int(bool(log)),
        first_tool=int(bool(choices)),
        both_tools=int(bool(field and log)),
        answer=int(answer),
        scope=int(bool(active)),
        final_scope=int(bool(timeline[-1])),
        scope_and_tool=int(bool(active and choices)),
        scope_and_answer=int(bool(active and answer)),
        tool_and_answer=int(bool(choices and answer)),
        all_three=int(bool(active and choices and answer)),
        any=int(bool(active or choices or answer)),
        scope_only=int(bool(active and not choices and not answer)),
        visible_snapshots=len(active),
        eligible_snapshots=sum(t < cut for t in active),
        eligible_batches=cut - 1,
        eligible_scope=int(first is not None and first < cut),
        eligible_answer=int(answer and not choices),
        first_tool_field=int(bool(choices and cut == field)),
        first_tool_log=int(bool(choices and cut == log)),
    )
    if choices and first is not None:
        counts[
            "scope_before_edit" if first < cut else "scope_same_batch" if first == cut else "scope_later"
        ] += 1
    return counts


def audit():
    paths = trajectory_cost.sources(trajectory_cost.DEFAULT)
    _require(tuple(p.name for p in paths) == trajectory_cost.FILES)
    counts = Counter()
    for path in paths:
        counts.update(_read(holmes_io.read_response(path)))
    _require(counts["investigations"] == len(paths))
    _require(counts["any"] == sum(counts["first_only_" + key] for key in ("field", "log", "scope", "answer")))
    _require(
        counts["any"]
        == counts["first_tool"]
        + counts["scope"]
        + counts["answer"]
        - counts["scope_and_tool"]
        - counts["scope_and_answer"]
        - counts["tool_and_answer"]
        + counts["all_three"]
    )
    _require(counts["first_tool"] == counts["field"] + counts["log"] - counts["both_tools"])
    _require(counts["first_tool"] == counts["first_tool_field"] + counts["first_tool_log"])
    _require(
        counts["scope_and_tool"]
        == sum(counts[k] for k in ("scope_before_edit", "scope_same_batch", "scope_later"))
    )
    _require(counts["answer"] == counts["eligible_answer"] + counts["tool_and_answer"])
    return {"version": 1, "original_path": True, "historical_edits_executed": 0, "counts": counts}


def main():
    try:
        report = audit()
    except Exception:  # noqa: BLE001 - avoid exposing archived messages or paths
        raise SystemExit("Could not check original review opportunities.") from None
    print(json.dumps(report, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
