"""Retrospectively check *one fixed answer* at each earlier whole-batch boundary.

This is an audit of the review rules, never a premise for an earlier model call.
No part of a response body is returned. No new calls are made.
"""

from __future__ import annotations

from collections import defaultdict

from scripts import drift_answer_evidence, drift_followup_masks
from triage import tool_coach
from triage.redecision import require


def _view(messages):
    # The temporary submission turn can occur at several depths of a check.
    # Compare only its public position and supporting references.
    return {
        key: (sources, overlaps)
        for key, (_, sources, overlaps) in drift_followup_masks._snapshot(messages).items()
    }


def _change(before, after, seen):
    if before is None:
        return "restored" if seen else "appeared"
    if after is None:
        return "lost"
    return "source" if before[0] != after[0] else "overlap"


def _contrast(result, before, after):
    if result == before:
        return "previous"
    if result == after:
        return "current"
    return "other"


def _control(batch, names, excluded):
    """Earlier uncited receipts, preferring the same tool. Not a randomized placebo."""
    available = set(names) - excluded - set(batch)
    if len(available) < len(batch):
        return []
    choices = []
    for n in batch:
        pick = min(available, key=lambda i: (names[i] != names[n], -i))
        available.remove(pick)
        choices.append(pick)
    return sorted(choices)


def _probe(prefix, issued, batch, control, previous, current, keys):
    views = {}

    def without(hidden):
        hidden = frozenset(hidden)
        if hidden not in views:
            views[hidden] = _view(drift_answer_evidence._without(prefix, issued, hidden))
        return views[hidden]

    whole = without(batch)
    singles = {n: without([n]) for n in batch}
    placebo = without(control) if control else None
    for k in keys:
        old, new = previous.get(k), current.get(k)
        yield (
            k,
            {
                "batch": batch,
                "without_batch": _contrast(whole.get(k), old, new),
                "singles": [
                    {"issued": n, "without": _contrast(view.get(k), old, new)} for n, view in singles.items()
                ],
                "control": {"issued": control, "without": _contrast(placebo.get(k), old, new)}
                if control
                else None,
            },
        )


def trace(messages, report):
    """Call after locate. Include checks that have already disappeared at submission."""
    if report["last"] != "answer":
        return []
    arrivals = tool_coach._arrivals(messages, latest_only=False)
    issued = {req["id"]: pos["issued"] for pos, req, _ in arrivals}
    require(len(issued) == len(arrivals) == report["calls"])
    batches = defaultdict(dict)
    for pos, req, _ in arrivals:
        batches[pos["visible_from"]][pos["issued"]] = req["function"]["name"]
    steps = [i for i, m in enumerate(messages) if m["role"] == "assistant"]
    require(len(steps) == report["turns"] and set(batches) == set(range(2, len(steps) + 1)))

    stories, previous, names = {}, {}, {}
    for turn, end in enumerate(steps, 1):
        prefix = [*messages[:end], messages[-1]]
        current = _view(prefix)
        names.update(batches[turn])
        keys = sorted(
            (k for k in previous.keys() | current.keys() if previous.get(k) != current.get(k)), key=str
        )
        if not keys:
            continue
        cited = {
            n for view in (previous, current) for sources, extra in view.values() for n in sources + extra
        }
        require(cited <= names.keys())
        comparisons = {}
        if turn > 1:
            batch = sorted(batches[turn])
            control = _control(batch, names, cited)
            comparisons = dict(_probe(prefix, issued, batch, control, previous, current, keys))
        for k in keys:
            change = _change(previous.get(k), current.get(k), k in stories)
            sources, overlaps = current.get(k, ([], []))
            stories.setdefault(k, []).append(
                {
                    "turn": turn,
                    "change": change,
                    "sources": sources,
                    "overlaps": overlaps,
                    **comparisons.get(k, {}),
                }
            )
        previous = current
    return [
        {
            **drift_followup_masks._label(k),
            "submitted": len(steps),
            "at_submission": k in previous,
            "changes": changes,
        }
        for k, changes in stories.items()
    ]


_CHANGE = {
    "appeared": "首次能提示",
    "lost": "提示消失",
    "restored": "提示恢复",
    "source": "主来源改变",
    "overlap": "重叠说明改变",
}
_RESULT = {"previous": "回到前一轮", "current": "仍与当轮相同", "other": "另有变化"}


def _ids(numbers):
    return "、".join(f"#{n}" for n in numbers)


def describe(row):
    name = f"正文第 {row['line']} 行" if row["line"] else row["field"] or "报告格式"
    parts = [f"第 {row['submitted']} 轮提交的 {name}。"]
    for step in row["changes"]:
        when = f"第 {step['turn']} 轮" if step["turn"] > 1 else "未读工具回包时"
        note = when + _CHANGE[step["change"]]
        if step["sources"]:
            note += f"，依据 {_ids(step['sources'])}"
        if step["overlaps"]:
            note += f"，重叠页 {_ids(step['overlaps'])}"
        if "batch" in step:
            note += f"。遮住本批 {_ids(step['batch'])}，" + _RESULT[step["without_batch"]]
            if len(step["batch"]) > 1:
                restored = [r["issued"] for r in step["singles"] if r["without"] == "previous"]
                note += (
                    f"。单独遮住以下任一页可回到前一轮的状态（{_ids(restored)}）"
                    if restored
                    else "。单独遮一页均不能恢复前一轮的状态"
                )
        parts.append(note + "。")
    if not row["at_submission"]:
        parts.append("交卷时已无此提示，原因仍需核对。")
    return "".join(parts)
