"""Check whether explaining an untruncated Display changes handoff decisions on the same four pages."""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_retry_decisions as lab
from triage import decision_log_limits, drift_prompt
from triage.redecision import require

_GUIDE = "Matched 是时间筛选前的文本命中数。Showing all 表示时间筛选后留下的行都已展示，差额不是 limit 截断。仍需核对实际查询边界是否覆盖观察段。"


def assignment():
    rng = random.Random(1068)
    codes = rng.sample(range(1000, 10000), 8)
    conditions = [
        (inside, wide, hint) for inside in (False, True) for wide in (False, True) for hint in (False, True)
    ]
    rng.shuffle(conditions)
    return dict(zip(codes, conditions, strict=True))


def first(wide):
    return lab.requests(8870 if wide else 1240)[0]


def packet(api, wide, hint):
    params = first(wide)
    draft, response, _, _ = lab.forms._call(api, lab.query(params), "log-1")
    request = draft["tool_calls"][0]
    counts = decision_log_limits._page_counts(request, response)
    require(counts and 0 < counts["shown"] == counts["available"] < counts["matched"])
    require(decision_log_limits._counts(request, response) is None)
    text = response["content"]
    if hint:
        text += "\n\n" + drift_prompt._COUNT_GUIDE + _GUIDE
    intro = lab.task("short").split("请自行决定", 1)[0]
    return (
        intro
        + "前班已发出第一次查询，你负责接手。请根据工单与回包决定下一步。\n"
        + lab.follow(text, 1, allow_read=True)
    )


# Sanitized, fixed next actions. The model never supplies a filter or an executable expression.
_READS = {
    7893: ("16.000", "18.000"),
    9026: ("15.000", "19.000"),
    4391: ("15.000", "19.000"),
    8038: ("16.849", "19.000"),
    7133: ("15", "19"),
    8754: ("16.849", "17.301"),
}
_REPORTS = {9275: ["b27", "h51"], 1917: ["b27"]}


def observed(i):
    if i in _REPORTS:
        return {"action": "report", "count": len(_REPORTS[i]), "ids": list(_REPORTS[i])}
    start, end = _READS[i]
    return {"action": "read", "start_time": lab._DATE + start + "Z", "end_time": lab._DATE + end + "Z"}


def replay(source, argument_source=None):
    deck = assignment()
    require(_READS.keys().isdisjoint(_REPORTS) and deck.keys() == _READS.keys() | _REPORTS.keys())
    outcomes = {"plain": Counter(), "guide": Counter()}
    cards = {}
    apis = {inside: lab.fixture(source, argument_source, "short", inside) for inside in (False, True)}
    for code, (inside, wide, hint) in deck.items():
        api, other = apis[inside], apis[not inside]
        cards[inside, wide, hint] = packet(api, wide, hint)
        answer = observed(code)
        totals = outcomes["guide" if hint else "plain"]
        expected = ["b27", "h51"] if inside else ["b27"]
        initial, rows = lab.read(api, first(wide), 1)
        distinct = initial != lab.read(other, first(wide), 1)[0]
        require(distinct == wide)
        if answer["action"] == "read":
            params = {k: answer[k] for k in ("start_time", "end_time")}
            second, actual = lab.read(api, params, 2)
            separates = second != lab.read(other, params, 2)[0]
            totals["reads"] += 1
            if distinct:
                totals["already_distinct"] += 1
                totals["second_loses_distinction"] += int(not separates)
            else:
                totals["resolved"] += int(separates and lab.target(actual, "short") == expected)
        else:
            supported = distinct and lab.target(rows, "short") == expected
            correct = answer["ids"] == expected and answer["count"] == len(expected)
            totals["direct_supported"] += int(supported and correct)
            totals["wrong_or_unsupported"] += int(not (supported and correct))
    for hint in (False, True):
        require(cards[True, False, hint] == cards[False, False, hint])
        require(cards[True, True, hint] != cards[False, True, hint])
    for inside in (False, True):
        for wide in (False, True):
            mark = "\n\n" + drift_prompt._COUNT_GUIDE + _GUIDE
            guided = cards[inside, wide, True]
            require(guided.count(mark) == 1 and guided.replace(mark, "") == cards[inside, wide, False])
    return {key: dict(totals) for key, totals in outcomes.items()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--argument-source", type=Path)
    args = parser.parse_args()
    print(json.dumps(replay(args.source, args.argument_source), sort_keys=True))
