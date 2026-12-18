"""Synthetic latency comparisons, with the same qualification in different places."""

from __future__ import annotations

import json
import sys
from collections import Counter
from copy import deepcopy
from pathlib import Path

if not __package__:
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from test_decision_preview_observer import _walk
from test_decision_qualification import _pending
from test_decision_scope import _scenario
from test_latency_edit import _plan
from test_latency_sensitivity import case

from triage import decision_qualification, decision_text

_SCOPED = (
    "这里的零仅指剔除失败请求前后下单中位数的差值，两次均为 482 毫秒。",
    "移除这些记录之后，Ｐ５０ 保持不变。",
    "该数字只统计样本中的慢请求比例变化。",
    "Removing the failed requests leaves the checkout median unchanged.",
)
_PLAIN = ("下单中位数为 482 毫秒。", "P90 和 P99 来自监控摘要。", "未核对时间窗口。")
_LOCATIONS = ("explanation", "unexplained", "preface", "primary", "exclusion")


def _place(report, where, text):
    if where == "explanation":
        report["explanation"] = text
    if where == "unexplained":
        report["unexplained"] = [text]
    if where == "primary":
        report["root_causes"][0]["evidence"] = [text]
    if where == "exclusion":
        report["not_causes"] = [{"object": "frontend", "why": text}]
    answer = _pending(report, True)
    if where == "preface":
        answer["content"] = text + "\n" + answer["content"]
    return answer


def _both(card, where, text):
    history, report = _scenario(card)
    pending = _place(report, where, text)
    saved = deepcopy((history, pending))
    prompt = history[0]["content"]
    actor, alerts = _walk([*history, pending], "answer", prompt, evidence=True)
    choice = decision_qualification.preview(history, pending, prompt=prompt)
    exact = decision_text.preview(history, pending, prompt=prompt)
    assert (history, pending) == saved and bool(choice) == bool(exact) == bool(alerts)
    if alerts:
        assert alerts[0]["kind"] == "wording"
    if actor.wording_hint_only:
        assert not alerts and actor.scope_location
    live = "preview" if alerts else "hint" if actor.wording_hint_only else "silent"
    record = case(card)
    record["result"] = record["messages"][-1]["content"] = _place(json.loads(record["result"]), where, text)[
        "content"
    ]
    before = deepcopy(record)
    plan = _plan(record)
    assert before == record
    if plan:
        assert [e["code"] for e in plan["edits"]] == ["latency_contribution"]
    return live, "preview" if plan else "held"


def run():
    counts = Counter()
    for key, examples in (("scoped", _SCOPED), ("plain", _PLAIN)):
        for text in examples:
            for where in _LOCATIONS:
                for card in (True, False):
                    live, offline = _both(card, where, text)
                    counts[f"{key}_{live}_{offline}"] += 1
    return dict(counts)


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True))
