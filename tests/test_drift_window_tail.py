"""Observe partial time coverage without using results or changing the action verdict."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from test_cart_stream import _ARGS
from test_decision_observer import _choose, _inspect, _tools
from test_decision_preview_observer import _model
from test_drift_example import _demo
from test_drift_windows import _history
from test_log_funnel import page as full_page
from test_log_stages import POD, STAMP, TERM, page, record

from scripts import drift_clock_authors as authors
from scripts import drift_windows
from triage import decision_windows as windows
from triage.decision_drift_observer import DriftObserver

_START = "2025-12-31T23:59:58"
_NEXT = "2025-12-31T23:59:59"


def _mixed(*, unclosed=False):
    a = page(start_time=_START + ".500Z", end_time=_START + ".830Z", exclude_filter=None, limit=1)
    p, text = full_page(include=TERM, exclude=None, available=1)
    p.update(start_time=_START + ".250Z", end_time=_NEXT + ".830Z")
    text = (
        text.replace("private-pattern", _NEXT + ".700Z")
        .replace(p["pod_name"], POD)
        .replace(
            "-60 (UTC) to now (UTC)\n  Started: 1 minute before end time",
            f"{p['start_time']} (UTC) to {p['end_time']} (UTC) (1 second)",
        )
    )
    p["pod_name"] = POD
    if unclosed:
        text = text.replace(STAMP, _NEXT + "Z")
    return record(a, (p, "\n" + text))["messages"]


def test_one_closed_tick_of_overlap_is_not_disjoint():
    h, archive = _history(0, 830, retry=False)
    c, rows = drift_windows.audit(h, archive)
    assert c["disjoint"] == 0 and c["tail_empty"] == 1
    assert rows["tail"][0]["tail_ms"] == 830
    assert rows["tail"][0]["archive"] == 1
    assert "提前" not in windows.describe(rows["tail"][0])


@pytest.mark.parametrize("end", [_NEXT + "Z", _NEXT + ".000Z", _NEXT + ".123456Z", "now"])
def test_no_notice_for_lead_only_or_unsupported_right_boundary(end):
    h = _mixed()
    fn = h[2]["tool_calls"][0]["function"]
    fn["arguments"] = json.dumps({**json.loads(fn["arguments"]), "end_time": end})
    assert not list(windows.checks(2, [(2, h[2]["tool_calls"][0])]))


def test_wider_retry_is_also_a_shortened_request_with_its_own_receipt():
    h = _mixed()
    before = deepcopy(h)
    rows = windows.timeline(h)
    first, second = rows
    assert first["page"]["visible_from"] == 2
    (follow,) = first["expansions"]
    assert second == {
        "turn": 2,
        "issued": 2,
        "tail_ms": 830,
        "requested_ms": [250, 1830],
        "effective_ms": [0, 1000],
        "page": {"visible_from": 3, "available": 1, "shown": 1},
    }
    assert follow["page"] == second["page"] and follow["page"] is not second["page"]
    for i, n in enumerate((1, 3, 5), 1):
        assert windows.timeline(h[:n]) == windows.through(rows, i)
    assert h == before
    assert (
        windows.describe(second)
        == "第 2 轮 #2 整秒版与请求有交集，但筛选范围少了末尾 830 毫秒。起点提前了 250 毫秒。第 3 轮看到 1 行。"
    )


def test_unclosed_nonempty_page_confirms_nothing_even_at_effective_end():
    h = _mixed(unclosed=True)
    assert windows.timeline(h) == windows.timeline(h[:3])
    first, second = windows.timeline(h)
    assert "page" not in first["expansions"][0] and "page" not in second


def test_pre_dispatch_parallel_checks_and_default_verdict():
    h = _mixed()
    h[0]["tool_calls"] += h[2]["tool_calls"]
    actor = DriftObserver([], **_ARGS, compare_windows=True)
    message = _model(h[0])
    _inspect(actor, message)
    _choose(actor, [], message, tools=_tools())
    comparison = actor.current["window_comparison"]
    assert comparison["checks"] == windows.timeline(h[:1])[:1]
    assert comparison["tail_checks"] == [
        {"turn": 1, "issued": 2, "tail_ms": 830, "requested_ms": [250, 1830], "effective_ms": [0, 1000]}
    ]
    assert not actor.first_action and not actor.first


def test_cli_counts_and_visibility(tmp_path):
    data = {"messages": _mixed(), "compacted": False}

    def report(*flags):
        return _demo(tmp_path, "--compare-windows", *flags, data=data)

    first = json.loads(report("--json", "--through-turn", "1"))
    assert "tail" not in first["window_comparison"]
    middle = json.loads(report("--json", "--through-turn", "2"))
    assert middle["window_comparison"]["tail"] == {
        "calls": 1,
        "runs": 1,
        "turns": 1,
        "unverified": 1,
        "empty": 0,
        "nonempty": 0,
    }
    assert "page" not in middle["records"][0]["window_tail_checks"][0]
    final = json.loads(report("--json"))
    counts = final.pop("window_comparison")
    assert counts["calls"] == 1
    assert counts["tail"] == {"calls": 1, "runs": 1, "turns": 1, "unverified": 0, "empty": 0, "nonempty": 1}
    row = final["records"][0]
    assert row.pop("window_checks") + row.pop("window_tail_checks") == windows.timeline(data["messages"])
    assert final == json.loads(_demo(tmp_path, "--json", data=data))
    after = report()
    assert "少了末尾 830 毫秒" in after and "有返回行也无法确认查到了末尾" in after
    assert not any(x in after for x in [TERM, POD, "2025", "private", "**首次**"])


def test_author_drafts_detect_all_six_incomplete_windows():
    def check(batch):
        template = _history()[0][0]["tool_calls"][0]
        drafts = []
        for n, p in enumerate(batch, 1):
            req = deepcopy(template)
            req["function"]["arguments"] = json.dumps(p)
            drafts.append((n, req))
        return windows.partition(windows.checks(1, drafts))

    for batch, changes in zip(authors.fixture("drafts"), authors.fixture("preview_review"), strict=True):
        disjoint, tails = check(batch)
        assert len(disjoint) == len(tails) == 1
        assert {e["issued"] for e in disjoint + tails} == {edit["request"] for edit in changes}
        assert check(authors.revise(batch, changes)) == ([], [])
