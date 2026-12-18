"""Optional window comparisons must not count tool semantics as action errors."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from test_drift_example import _demo
from test_drift_windows import _history
from test_log_funnel import page as full_page
from test_log_stages import POD, TERM, page, record

from triage import decision_windows as windows


def _retry():
    start = "2025-12-31T23:59:58"
    a = page(start_time=start + ".500Z", end_time=start + ".830Z", exclude_filter=None, limit=1)
    p, text = full_page(include=TERM, exclude=None, available=2)
    text = text.replace(p["pod_name"], POD).replace(
        "-60 (UTC) to now (UTC)\n  Started: 1 minute before end time",
        start + "Z (UTC) to 2025-12-31T23:59:59Z (UTC) (1 second)",
    )
    p.update(pod_name=POD, start_time=start + "Z", end_time="2025-12-31T23:59:59Z")
    return record(a, (p, "\n" + text))["messages"]


def test_no_earlier_exposure_and_limited_page():
    h = _retry()
    saved = deepcopy(h)
    rows = windows.timeline(h)
    (event,) = rows
    assert event["turn"] == 1 and event["page"]["visible_from"] == 2
    (retry,) = event["expansions"]
    assert retry["turn"] == 2 and retry["page"] == {"visible_from": 3, "available": 2, "shown": 1}
    for i, n in enumerate((1, 3, 5), 1):
        assert windows.timeline(h[:n]) == windows.through(rows, i)
    assert "2 行中展示了 1 行" in windows.describe(event)
    assert saved == h


@pytest.mark.parametrize("corrupt", ["status", "echo", "footer", "error"])
def test_unverified_page_removes_only_later_annotations(corrupt):
    h = _retry()
    if corrupt == "status":
        h[1]["status"] = "success"
    elif corrupt == "error":
        h[1]["error"] = "private"
    elif corrupt == "echo":
        h[1]["content"] = h[1]["content"].replace(TERM, "other", 1)
    else:
        h[1]["content"] = h[1]["content"].replace("2026-01-01T00:00:00", "2024-01-01T00:00:00")
    assert windows.timeline(h) == windows.timeline(h[:1])


def test_same_second_retry_is_not_shown_as_a_wider_effective_window():
    h, _ = _history()
    rows = windows.timeline(h)
    assert len(rows) == 2 and all("expansions" not in e for e in rows)
    h[0]["tool_calls"] += h.pop(2)["tool_calls"]
    h[1], h[2] = h[2], h[1]
    assert [(e["turn"], e["issued"]) for e in windows.timeline(h)] == [(1, 1), (1, 2)]


def test_cli_opt_in_keeps_action_report_identical_and_times_independent(tmp_path):
    data = {"messages": _retry(), "compacted": False}

    def demo(*args):
        return _demo(tmp_path, "--compare-windows", *args, data=data)

    before = demo("--through-turn", "1")
    assert "第 1 轮 #1" in before and "第 2 轮" not in before and "看到" not in before
    middle = demo("--through-turn", "2")
    assert "第 2 轮 #2 仅扩" in middle and "第 3 轮" not in middle
    after = demo()
    assert "第 3 轮看到 2 行中展示了 1 行" in after
    assert all(v not in after for v in [TERM, POD, "2025-12", "private", "**首次**"])
    both = json.loads(demo("--json"))
    assert both.pop("window_comparison")["calls"] == 1
    assert both["records"][0].pop("window_checks") == windows.timeline(data["messages"])
    assert both == json.loads(_demo(tmp_path, "--json", data=data))
