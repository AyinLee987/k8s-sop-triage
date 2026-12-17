"""Apply the same per-question opportunity limits to frozen tool triggers. No replay or truncation."""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from itertools import accumulate, pairwise

from scripts import decision_coverage, dispatch_coverage, review_queue_audit
from triage import holmes_io

_require = dispatch_coverage._require
_PROFILES = {
    "isolated_fields": "同批无其他提醒的字段草稿",
    "tool_preview": "同批唯一工具草稿",
    "observer": "任一逐轮提示",
}
_LIMITS = ("full", "turns", "calls", "both", "equal_batches")


def _freeze(raw):
    row = decision_coverage._freeze(raw)
    messages = holmes_io.evidence_history(raw)
    batches = [len(m.get("tool_calls") or ()) for m in messages if m["role"] == "assistant"]
    _require(
        len(batches) == row["turns"]
        and batches[-1] == 0
        and all(batches[:-1])
        and sum(batches) == sum(m["role"] == "tool" for m in messages)
    )
    return {**row, "through": tuple(accumulate(batches[:-1]))}


def _limits(group):
    # Independent minima can come from different investigations. Never
    # invent a reply, remove a sibling or use part of a concurrent batch.
    turns = min(len(r["through"]) for r in group)
    calls = min((r["through"] or (0,))[-1] for r in group)
    for row in group:
        full = len(row["through"])
        call_bound = sum(t <= calls for t in row["through"])
        row["caps"] = {"full": full, "turns": turns, "calls": call_bound, "both": min(turns, call_bound)}
    # For the final control also require identical opportunity counts after
    # the call ceiling has excluded an indivisible batch in any sibling.
    shared = min(r["caps"]["both"] for r in group)
    for row in group:
        row["caps"]["equal_batches"] = shared


def _prepare(screens):
    groups = defaultdict(list)
    for name, row in screens.items():
        question, _, repeat = name.partition("-")
        _require(repeat in ("r1.json", "r2.json", "r3.json"))
        through = row["through"]
        _require(len(through) + 1 == row["turns"])
        _require(all(type(n) is int and n > prior for prior, n in pairwise((0, *through))))
        groups[question].append(row)
    _require(groups and all(len(group) == 3 for group in groups.values()))
    for group in groups.values():
        _limits(group)
    for row in screens.values():
        end = row["first"]["answer_preview"]
        _require(end is None or end == row["turns"])
        row["answer"] = end is not None
        row["hits"] = {}
        for profile in _PROFILES:
            first = row["first"][profile]
            row["hits"][profile] = {
                key: first is not None and first <= cutoff for key, cutoff in row["caps"].items()
            }


def _counts(rows, labels, names):
    return {
        "runs": len(names),
        "failed": sum(not labels[n]["passed"] for n in names),
        "also_answer": sum(rows[n]["answer"] for n in names),
    }


def summarize(rows, labels):
    questions = decision_coverage._cohort(rows, labels)
    profiles = {}
    for profile in _PROFILES:
        profiles[profile] = {}
        for limit in _LIMITS:
            names = [n for n, row in rows.items() if row["hits"][profile][limit]]
            profiles[profile][limit] = _counts(rows, labels, names)
    budgets = {}
    for limit in _LIMITS:
        budgets[limit] = {
            "batches": sum(row["caps"][limit] for row in rows.values()),
            "calls": sum((0, *row["through"])[row["caps"][limit]] for row in rows.values()),
        }
    return {
        "runs": len(rows),
        "questions": len(questions),
        "answer": {
            k: v
            for k, v in _counts(rows, labels, [n for n, row in rows.items() if row["answer"]]).items()
            if k != "also_answer"
        },
        "budgets": budgets,
        "profiles": profiles,
    }


def collect():
    screens, digests = dispatch_coverage._screens(_freeze)
    _prepare(screens)
    labels, checks = review_queue_audit.checked_grades(screens, digests, verify_snapshot=True)
    return {"version": 1, **checks, **summarize(screens, labels)}


def render(data):
    names = ("完整工具过程", "限制轮数", "限制调用数", "同时限制两项", "再按完整批次对齐轮数")
    lines = [
        "各格依次为有提示的调查份数和其中原未通过的份数。终稿位置单列。",
        "",
        "| 同题限制 | 工具轮数 | 调用数 | " + " | ".join(_PROFILES.values()) + " |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for key, name in zip(_LIMITS, names, strict=True):
        b = data["budgets"][key]
        cells = [f"{b['batches']}", f"{b['calls']}"]
        for profile in _PROFILES:
            r = data["profiles"][profile][key]
            cells.append(f"{r['runs']} / {r['failed']}")
        lines.append("| " + name + " | " + " | ".join(cells) + " |")
    end = data["answer"]
    lines.extend(
        [
            "",
            f"原答复预览共 {end['runs']} 份，其中 {end['failed']} 份原未通过。没有为截短的调查生成新答复。",
            "限额仅用于事后比较首次提示的出现时间，不能推算减少调用后的通过率。",
        ]
    )
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        report = collect()
        print(json.dumps(report, sort_keys=True, allow_nan=False) if args.json else render(report))
    except Exception:  # noqa: BLE001 - never print input records or grades
        parser.exit(2, "Could not verify the opportunity comparison.\n")


if __name__ == "__main__":
    main()
