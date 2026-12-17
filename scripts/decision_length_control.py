"""Compare original review flags to hindsight selection by investigation length, within question."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from itertools import combinations, product

from scripts import decision_coverage, dispatch_coverage

_require = dispatch_coverage._require
_PROFILES = decision_coverage._PROFILES


def _plans(questions, screens, selected):
    # Plan selection does not take labels. With eight triplets this visits
    # at most 3**8 plans, so every tied choice can be retained.
    pools = []
    for members in questions.values():
        count = sum(n in selected for n in members)
        pools.append(tuple(combinations(members, count)))
    for groups in product(*pools):
        names = tuple(n for group in groups for n in group)
        yield names, sum(screens[n]["turns"] for n in names)


def _compare(questions, screens, labels, key):
    selected = {n for n, r in screens.items() if r["first"][key] is not None}
    turns = sum(screens[n]["turns"] for n in selected)
    failed = sum(not labels[n]["passed"] for n in selected)
    # The largest possible sum is attained by choosing the longest k
    # investigations in every question. Do not break ties using outcomes.
    buckets = Counter()
    longest = -1
    overlaps = []
    for names, length in _plans(questions, screens, selected):
        buckets[length, sum(not labels[n]["passed"] for n in names)] += 1
        if length > longest:
            longest = length
            overlaps.clear()
        if length == longest:
            common = selected.intersection(names)
            overlaps.append((len(common), sum(not labels[n]["passed"] for n in common)))
    _require(buckets[turns, failed] and longest >= turns)
    high = [hits for (t, hits) in buckets if t == longest]
    shared, shared_failures = zip(*overlaps, strict=True)
    return {
        "selected": len(selected),
        "failed": failed,
        "turns": turns,
        "plans": sum(buckets.values()),
        "longest": {
            "turns": longest,
            "plans": sum(buckets[longest, k] for k in high),
            "min_failed": min(high),
            "max_failed": max(high),
            "shared_runs": [min(shared), max(shared)],
            "shared_failed": [min(shared_failures), max(shared_failures)],
        },
        "within_turns": {
            "plans": sum(n for (t, _), n in buckets.items() if t <= turns),
            "at_least": sum(n for (t, k), n in buckets.items() if t <= turns and k >= failed),
            "strictly_shorter_at_least": sum(n for (t, k), n in buckets.items() if t < turns and k >= failed),
        },
    }


def summarize(screens, labels):
    questions = decision_coverage._cohort(screens, labels)
    return {
        "runs": len(screens),
        "questions": len(questions),
        "turns": sum(row["turns"] for row in screens.values()),
        "profiles": {key: _compare(questions, screens, labels, key) for key in _PROFILES},
    }


def collect():
    screens, labels, checks = dispatch_coverage._checked(decision_coverage._freeze)
    return {"version": 1, **checks, **summarize(screens, labels)}


def _range_text(lo, hi):
    return str(lo) if lo == hi else f"{lo} 至 {hi}"


def render(data):
    lines = [
        "每题保持选中调查的份数，和直接选最长的调查比较。有并列时保留所有选法。",
        "",
        "| 提醒范围 | 选中份数 | 原调查总轮数 | 覆盖原未通过 | 选最长时总轮数 | 选最长时覆盖原未通过 | 共同选中的调查 | 总轮数不增加时覆盖相同或更多原未通过的比例 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for key, title in _PROFILES.items():
        row = data["profiles"][key]
        longest, budget = row["longest"], row["within_turns"]
        spread = _range_text(longest["min_failed"], longest["max_failed"])
        overlap = _range_text(*longest["shared_runs"])
        lines.append(
            f"| {title} | {row['selected']} | {row['turns']} | {row['failed']} | {longest['turns']} |"
            f" {spread} | {overlap} | {budget['at_least']}/{budget['plans']} |"
        )
    lines.extend(
        [
            "",
            "轮数按原调查中所有助手决策计，含答复。总轮数限制可在题间调剂。包含原方案与并列。",
            "总轮数只能在调查结束后获取。它不表示模型费用、人工阅读耗时或纠错后的轮数。",
        ]
    )
    return "\n".join(lines)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--json", action="store_true")
    args = cli.parse_args(argv)
    try:
        report = collect()
        print(json.dumps(report, sort_keys=True, allow_nan=False) if args.json else render(report))
    except Exception:  # noqa: BLE001 - never print input records or per-run labels
        cli.exit(2, "Could not verify original review length controls.\n")


if __name__ == "__main__":
    main()
