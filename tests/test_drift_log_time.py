"""A timestamp defect precedes its own diagnostic. Verify both with and without later evidence."""

from argparse import Namespace
from copy import deepcopy

import pytest
from test_decision_log_time import _BOTH, _time
from test_tool_localization_query import _raw

from scripts import decision_drift as cli
from scripts import drift_stream_replay as stream
from triage import decision_drift


def _pair():
    h = _raw([_time()], [_time()])["messages"]
    steps = []
    for i, msg in enumerate(h):
        if msg["role"] == "assistant":
            current = decision_drift.pending(h[: i + 1], compacted=False)
            current["seen_issue"] = []
            current["seen_with_time"] = decision_drift.locate(h[: i + 1], compacted=False)["first_with_time"]
            steps.append((current, []))
    return h, steps, decision_drift.locate(h, compacted=False)


def test_preserve_legacy_counts_without_hiding_earlier_log_time_warning(monkeypatch):
    h, steps, report = _pair()
    monkeypatch.setattr(cli.dispatch_review, "_inputs", lambda args: [("example", h)])
    full = cli.collect(Namespace(stdin=False, verify=True))
    assert full["issues"]["with_issue"] == 0
    assert full["time_scope"] == {
        "drafts": 2,
        "matching_diagnostics": 2,
        "repeated": 1,
        "with_issue_including_time": 1,
        "earlier_runs": 0,
        "additional_runs": 1,
    }
    old = deepcopy(full)
    text = cli.render(full)
    assert full == old
    assert "未定位到" not in text and text.count("**首次**") == 1 and text.count("**后续**") == 1
    assert "第 1 轮 发出 #1" in text and "end_time" in text
    assert "#1 在第 2 轮已返回同一字段" in text
    assert all(s not in text for s in ("boutique", "shipping", "tool_call", "Unknown string"))
    first = cli.collect(Namespace(stdin=False, verify=True, through_turn=1))
    assert first["time_scope"]["matching_diagnostics"] == 0
    assert "第 2 轮" not in cli.render(first) and "已看到 0 次匹配" in cli.render(first)
    assert "已看到 2 次匹配" in text and "0 份能定位" not in text
    counts = stream.check(steps, report)
    assert counts["time_runs"] == counts["time_repeat"] == counts["time_only"] == 1
    assert counts["time_draft"] == counts["time_reply"] == 2


def test_both_fields_are_not_resolved_by_a_generic_reply(monkeypatch):
    h = _raw([_time(_BOTH)])["messages"]
    monkeypatch.setattr(cli.dispatch_review, "_inputs", lambda args: [("example", h)])
    result = cli.collect(Namespace(stdin=False, verify=True))
    text = cli.render(result)
    assert "start_time 和 end_time" in text and "无法区分报错位置" in text
    assert "查到当前时刻" not in text


@pytest.mark.parametrize(
    "fault", ["first", "early", "prior", "stale", "lost", "ghost", "tied", "bool", "scope"]
)
def test_mutations_are_detected_by_the_stream_and_cli(fault):
    h, steps, report = _pair()
    times = report["time_checks"]
    if fault == "first":
        report["first_with_time"] = []
    elif fault == "early":
        times[1]["visible_from"] = 1
    elif fault == "prior":
        times[2]["prior"] = [True]
    elif fault == "stale":
        times[2]["prior_visible_from"] = 1
    elif fault == "ghost":
        times[-1]["visible_from"] = 4
    elif fault == "lost":
        times.pop()
    elif fault == "tied":
        times[1], times[2] = times[2], times[1]
    elif fault == "bool":
        times[0]["turn"] = True
    else:
        times[-1]["fields"] = ["start_time"]
    with pytest.raises(ValueError):
        cli._check_steps(h, report)
    with pytest.raises(ValueError):
        stream.check(steps, report)
