"""Do not infer a missing log or reader success from a merged result."""

from types import SimpleNamespace

import pytest
from test_log_observer import fetch_pod_logs, sample
from test_log_window_capture import _sample

from triage import drift_prompt, log_observer
from triage import log_source_capture as capture


@pytest.mark.parametrize("failed", [True, False])
@pytest.mark.parametrize("code", [None, 1])
def test_nonzero_and_timeout_do_not_imply_a_missing_event(failed, code):
    tool, p, sources = sample()
    sources[False].logs[0].container = "server"
    if not failed:
        sources[True].logs, sources[False].logs = sources[False].logs, []
    sources[failed].return_code = code
    sources[failed].error = "private exception"
    result, note = log_observer.profile(fetch_pod_logs, tool, p, source_status=True)
    assert result is p.result and p.calls == 1 and tool._fetch_kubectl_logs.call_count == 2
    assert note == {
        "check": "sources",
        "current": "read" if failed else "failed",
        "previous": "failed" if failed else "read",
    }
    text = log_observer.describe(note)
    assert "private" not in text and "无法判断失败端有无相关记录" in text
    assert ("前一容器读取失败" in text) == failed


@pytest.mark.parametrize(
    "bad",
    [
        "unknown",
        "invalid_status",
        "bool",
        "multi",
        "wrong_container",
        "count",
        "both_failed",
        "duplicate",
        "feature",
        "missing",
    ],
)
def test_unknown_or_contradictory_readers_cannot_certify_the_merge(bad):
    tool, p, sources = sample()
    sources[False].logs[0].container = "server"
    previous = sources[True]
    if bad == "unknown":
        previous.return_code = None
    if bad == "invalid_status":
        previous.error = "error"
    if bad == "bool":
        previous.return_code = False
    if bad == "multi":
        previous.has_multiple_containers = True
    if bad == "wrong_container":
        sources[False].logs[0].container = "other/server"
    if bad == "count":
        previous.logs = [SimpleNamespace(content="other", container="server")]
    if bad == "both_failed":
        for s in sources.values():
            s.logs = []
            s.return_code = 1
            s.error = "failed"
        p.result.return_code = 1
    if bad == "duplicate":
        p.extra = True
    if bad == "missing":
        sources[False].logs = []
    result, note = log_observer.profile(
        fetch_pod_logs, tool, p, source_status=1 if bad == "feature" else True
    )
    assert result is p.result and p.calls == 1 and note is None


def test_reading_a_row_does_not_certify_its_clock_or_release_text():
    inputs, text = _sample()
    inputs[0][0].timestamp_ms = None
    data = capture.measure(*inputs, with_window=True)
    assert capture.finish(data, inputs[1], text) == {"check": "sources"}
    with pytest.raises(ValueError):
        capture.finish(data, inputs[1], "changed" + text)


@pytest.mark.parametrize("a,b", [(-500, -830), (0, -830), (-500, 0), (0, 0)])
def test_three_source_notes_still_fit_for_time_empty_results(a, b):
    info = {
        "check": "sources",
        "current": "read",
        "previous": "failed",
        "window": {
            "check": "window",
            "start_shift_ms": a,
            "end_shift_ms": b,
            "requested_hits": 50000 if b else 0,
        },
    }
    note = capture.describe(info)
    assert note.count("前一容器读取失败") == 1 and "工具解析的毫秒时间" in note
    assert "业务事件次数" in note and "本次已读日志" in note
    assert 3 * len((f"\n\n{drift_prompt._READER_GUIDE}第 99 轮 #111。" + note).encode()) <= 1024
