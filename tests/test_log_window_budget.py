"""Test byte estimates independently against temporary synthetic inputs."""

from collections import Counter

import pytest
from test_log_window_batch import _fixture

from scripts import log_window_budget as budget
from triage import log_window_preflight


def _window():
    return log_window_preflight.Window((16849, 17301), (16000, 17000), "upstream")


def test_two_actual_empty_notes_match_short_cost_estimate():
    batch, history, *_ = _fixture(empty=True)
    suggested = batch.input(history, compacted=False)
    for index, number in ((2, 2), (3, 1)):
        estimate = budget._size(1, number, _window(), empty=True, outside=1234)
        row = history[index]["content"]
        wire = suggested[index]["content"]
        assert wire.startswith(row) and len(wire[len(row) :].encode()) == estimate.low
        assert estimate.read_high - estimate.low == 3
        assert estimate.high - estimate.read_high == len("前一容器读取失败。".encode())


@pytest.mark.parametrize(
    "prior,label", [(724, "fits"), (725, "uncertain"), (774, "uncertain"), (775, "too_long")]
)
def test_every_candidate_in_batch_competes_for_budget(prior, label):
    counters = Counter()
    items = [budget.Size("disjoint", True, 150, 175, 151), budget.Size("whole_seconds", False, 100, 125, 100)]
    budget._capacity(items, prior, counters)
    assert counters["risk_" + label] == counters["time_empty_risk_" + label] == 1
    assert counters["all_" + label] == 2 and counters["risk_with_prior"] == 1
    assert counters["risk_max_bytes"] == prior + 300
    assert counters["risk_max_if_previous_read"] == prior + 251


def test_three_empty_results_fit_even_with_missing_previous_and_five_digit_counts():
    items = [budget._size(99, i, _window(), empty=True, outside=50000) for i in (111, 112, 113)]
    assert sum(s.high for s in items) <= 1024
    note = budget.log_window_capture.describe(
        {
            "start_shift_ms": -849,
            "end_shift_ms": -301,
            "previous": "failed",
            "requested_hits": 50000,
        }
    )
    for text in (
        "前一容器读取失败",
        "仅用本次已读日志",
        "工具解析的毫秒时间",
        "原文本条件",
        "请求边界",
        "显示上限前有 50000 行",
        "不能据此判断业务事件次数",
    ):
        assert text in note


def test_size_changes_with_actual_digits_but_aligned_windows_cannot_recover_rows():
    w = log_window_preflight.Window((16000, 17000), (16000, 17000), "upstream")
    initial = budget._size(1, 9, w, empty=True, outside=1000)
    assert initial.low == initial.read_high
    assert budget._size(10, 10, w, empty=True, outside=1000).low == initial.low + 2
    with pytest.raises(ValueError):
        budget._size(1, 9, w, empty=True, outside=0)
