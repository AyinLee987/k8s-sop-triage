"""Select one replayable supplement for a reader. Never include the diagnosis or error labels."""

from __future__ import annotations

import json
from collections import Counter
from copy import deepcopy

from triage.holmes_io import parse_object
from triage.redecision import require

from . import checkout_components as components
from . import checkout_critique as critic
from . import checkout_self_review as form
from . import checkout_witness as lab

ARMS = ("default", "targeted")


def restore(ref, now, proposal):
    return tuple(critic.restore(view, rows) for view, rows in zip((ref, now), proposal, strict=True))


def _contradicts_lead(ref, now, paths, claim):
    if claim == "?":
        return False
    actual = components._leaders(lab.growth(ref, now, paths))
    return set(claim) != ({form.TAGS[k] for k in actual} or {"-"})


def _lead_example(ref, now, claim, base):
    if claim == "?" or _contradicts_lead(ref, now, base, claim):
        return base
    for candidate in lab.alternatives(ref, now):
        if _contradicts_lead(ref, now, candidate, claim):
            return candidate
    return base


def select(ref, now, draft, arm):
    """Select by the first refutable interval, then by a definite growth claim."""
    require(arm in ARMS)
    form.validate(draft)
    require(ref.lines == now.lines)
    base = lab.extreme(ref), lab.extreme(now)
    if arm == "targeted":
        issues = critic.review(ref, now, draft)["issues"]
        for endpoints in issues.get("B", {}).values():
            for item in endpoints.values():
                if "possible" in item:
                    candidate = item["possible"]
                    restore(ref, now, candidate)
                    return candidate
        base = _lead_example(ref, now, draft["C"], base)
    return critic._proposal(ref, now, base)


def format_review(ref, now, draft, arm):
    plan = select(ref, now, draft, arm)
    restore(ref, now, plan)

    def gaps(view):
        choices = critic._budgets(view)
        return " 或 ".join(" ".join(f"{d}({keys})" for d, keys in seq) or "无" for seq in choices)

    def missing(rows):
        return " ".join(f"#{j} {k}[{s},{e}]" for j, k, s, e in rows) or "无"

    return "\n".join(
        [
            "按原记录复算。各段空白用毫秒数(可分摊类别)列出，每笔的各套排布只能选一套。",
            "前一笔。" + gaps(ref),
            "后一笔。" + gaps(now),
            "另给一套符合原记录的假设补全。# 后是完整路径中的位置，从 1 开始。只列原来缺的调用，其他空白给 X。实际分配未知。",
            "前一笔。" + missing(plan[0]),
            "后一笔。" + missing(plan[1]),
        ]
    )


def _outside(ref, now, proposal, draft):
    delta = lab.growth(ref, now, restore(ref, now, proposal))
    return any(not low <= delta[k] <= high for k, (low, high) in zip(form.NAMES, draft["B"], strict=True))


def audit():
    groups = Counter()
    for i in range(len(form.TASKS)):
        a, b = form.pair(i)
        correct = form.answer(i)
        default, targeted = [format_review(a, b, correct, arm) for arm in ARMS]
        require(default == targeted)
        groups["unchanged_controls"] += 1
        for j in range(len(form.NAMES)):
            for side in (0, 1):
                for sign in (-1, 1):
                    draft = deepcopy(correct)
                    draft["B"][j][side] += sign
                    narrow = (side == 0) == (sign == 1)
                    groups["narrow" if narrow else "wide"] += 1
                    base, selected = [select(a, b, draft, arm) for arm in ARMS]
                    require(base == select(a, b, correct, "default"))
                    for arm, example in zip(ARMS, (base, selected), strict=True):
                        hit = _outside(a, b, example, draft)
                        require(not hit or narrow)
                        if arm == "targeted":
                            require(hit == narrow)
                        groups[arm + "_refuted"] += int(hit)
                    if not narrow:
                        require(base == selected)
    sample = parse_object(form.SAMPLE.read_bytes())
    form.summarize(sample)
    (row,) = [r for r in sample["runs"] if r["id"] == 19279]
    a, b = form.pair(form.assignment()[row["id"]][0])
    real = row["answers"][0]
    lead = Counter()
    for ref, now in {(a, b) for a, b, _ in lab.samples()}:
        choice = lab.changes.compare(ref, now)
        old = choice["nondecreasing"]
        if old is None or choice["serial"] is not None:
            continue
        claim = "".join(form.TAGS[k] for k in old) or "-"
        base = lab.extreme(ref), lab.extreme(now)
        selected = _lead_example(ref, now, claim, base)
        lead["claims"] += 1
        for arm, paths in zip(ARMS, (base, selected), strict=True):
            proposal = critic._proposal(ref, now, paths)
            lead[arm + "_refuted"] += int(_contradicts_lead(ref, now, restore(ref, now, proposal), claim))
    return {
        "bounds": dict(groups),
        "old_rule": dict(lead),
        "archive_19279": {arm: _outside(a, b, select(a, b, real, arm), real) for arm in ARMS},
    }


if __name__ == "__main__":
    print(json.dumps(audit(), sort_keys=True))
