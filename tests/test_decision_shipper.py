"""The warning denominator is one sidecar page, never a sum over pages or a CPU diagnosis."""

import json
from copy import deepcopy

import pytest
from test_log_funnel import STAMP, page
from test_log_selection_observer import _history

from triage import decision_shipper as d

_START = "2025-12-31T23:59:00Z"


def _row(n, **edits):
    return {
        "timestamp": f"2025-12-31T23:59:{n:02}Z",
        "logger": "log-shipper",
        "message": d._WARNING,
        "severity": "warning",
        "batch": n,
        "records": 200,
        "took_ms": 812,
        **edits,
    }


def _page(*rows, pod="frontend-test-private", container="log-shipper", multi=True, include=None):
    params, text = page(
        total=len(rows), matched=len(rows), include=include, exclude=None, available=len(rows), limit=None
    )
    text = text.replace(params["pod_name"], pod).replace("-60 (UTC) to now", f"{_START} (UTC) to {STAMP}")
    params.update(pod_name=pod, start_time=_START, end_time=STAMP)
    marker = "Total logs found"
    if multi:
        text = text.replace(marker, "- Container(s): Multiple containers\n" + marker)
    lines = [f"{pod}/{container}: " + json.dumps(r) for r in rows]
    return "success", (params, "\n".join(lines + text.splitlines()[len(lines) :]))


def _answer(why="日志显示 1 次 collector busy", service="frontend"):
    not_cause = {"object": f"boutique/Deployment/{service} 新增的 log-shipper sidecar", "why": why}
    return {
        "role": "assistant",
        "content": json.dumps({"root_causes": [], "not_causes": [not_cause]}, ensure_ascii=False),
    }


def _see(h, answer=None):
    before = deepcopy(h)
    view = d.review(h, answer or _answer())
    assert h == before
    text = json.dumps(view)
    assert all(word not in text for word in ("private", "frontend", "2025-", "took_ms", "batch", "Pod"))
    return view


def test_a_sufficient_page_is_independent_of_a_parallel_duplicate():
    a, b = _row(1), _row(2)
    h = _history(_page(a), _page(a, b), batch=2)
    for _ in range(2):
        claim = _see(h)
        assert claim == {
            "field": "not_causes.0.why",
            "stated": 1,
            "page": {"turn": 1, "issued": 2, "visible_from": 2, "lines": [1, 2], "shown": 2, "available": 2},
            "overlaps": [{"issued": 1, "turn": 1, "visible_from": 2, "same_rows": 1}],
        }
        h[1:3] = reversed(h[1:3])
    assert not _see(_history(_page(a), _page(b)))
    repeated = _see(_history(_page(a, b), _page(a, b)))
    assert repeated["page"]["issued"] == 1 and repeated["overlaps"][0]["same_rows"] == 2
    assert not _see(_history(_page(a, b), _page(a, _row(3))))
    assert not _see(_history(_page(a, b), _page(a, pod="frontend-other")))
    assert _see(_history(_page(a, b)))["overlaps"] == []


@pytest.mark.parametrize(
    "change",
    [
        {"logger": "server"},
        {"severity": "error"},
        {"batch": 1},
        {"batch": False},
        {"batch": 0},
        {"message": "collector busy=false"},
        {"message": "collector busy"},
        {"records": True},
        {"records": 139},
        {"records": 421},
        {"took_ms": -1},
        {"took_ms": True},
        {"timestamp": _START},
        {"timestamp": "2026-01-01T00:00:01Z"},
        {"timestamp": "2025-12-31T23:59:02"},
        {"timestamp": "2025-12-31T23:59:02.1Z"},
        {"pod_name": "elsewhere"},
        {"bytes": 5000},
        {"level": "info"},
    ],
)
def test_only_increasing_distinct_batches_with_the_exact_logger_contract(change):
    assert not _see(_history(_page(_row(1), _row(2, **change))))


@pytest.mark.parametrize(
    "options",
    [
        {"container": "server"},
        {"container": "log-shipper2"},
        {"multi": False},
        {"include": "absent"},
        {"include": "b.*"},
        {"pod": "cartservice-private"},
    ],
)
def test_origin_and_literal_filters_must_match(options):
    assert not _see(_history(_page(_row(1), _row(2), **options)))


@pytest.mark.parametrize(
    "why",
    [
        "日志显示 2 次 collector busy",
        "日志显示 3 次 collector busy",
        "另外，日志显示 1 次 collector busy",
        "日志显示 1 次 collector busy（不含早期）",
        "日志显示 1 次 collector busy，后来更正为两次",
        "日志显示 1 次 collector busy？",
        "日志显示 1 次 collector busy，统计截至 23:59:01。",
        "23:59:02 前（日志显示 1 次 collector busy）",
        "日志显示 1 次 collector busy，统计范围为 batch 1。",
        "前五分钟（日志显示 1 次 collector busy）",
        "旧窗口（日志显示 1 次 collector busy）",
        "日志显示 1 次 collector busy，后来还有一次",
        "一个批次（日志显示 1 次 collector busy）",
        "日志显示 1 次 collector busy；collector busy 还有三次",
    ],
)
def test_no_edit_or_count_question_for_qualified_or_compatible_readings(why):
    h = _history(_page(_row(1), _row(2)))
    assert not _see(h, _answer(why))


def test_a_successful_flush_is_not_another_warning_and_mixed_rows_do_not_disclose_payload():
    ok = _row(2, severity="info", message="batch flushed", bytes=200 * 230)
    assert not _see(_history(_page(_row(1), ok)))
    h = _history(_page(_row(1), ok, _row(3)))
    assert _see(h)["page"]["lines"] == [1, 3]
    ok["bytes"] += 1
    assert not _see(_history(_page(_row(1), ok, _row(3))))


def test_parenthetical_count_and_the_response_name_are_both_checked():
    h = _history(_page(_row(1), _row(2)))
    answer = _answer("有 CPU 限流（日志显示 took_ms 800–900ms、1 次 collector busy，占不到2% 核），需要核实")
    assert _see(h, answer)["stated"] == 1
    h[-1]["name"] = "other"
    assert not _see(h, answer)


@pytest.mark.parametrize("fault", ["echo", "status", "id", "truncate", "wrong_count", "shifted"])
def test_the_record_must_be_available_with_its_original_header_and_page(fault):
    h = _history(_page(_row(1), _row(2)))
    msg = h[-1]
    if fault == "status":
        msg["status"] = "no_data"
    elif fault == "truncate":
        msg["content"] = msg["content"][:-5]
    else:
        old, new = {
            "echo": ("frontend-test-private", "frontend-other"),
            "id": ("tool_call_id", "unknown"),
            "wrong_count": ("Showing all 2 logs", "Showing all 3 logs"),
            "shifted": (STAMP, _START),
        }[fault]
        assert old in msg["content"]
        msg["content"] = msg["content"].replace(old, new, 1)
    assert not _see(h)
