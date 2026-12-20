"""An observed bound can change without changing a single displayed byte."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from test_log_funnel import INCLUDE, page
from test_log_observer import fetch_pod_logs, sample

from triage import log_observer, log_window_delta
from triage import log_window_capture as capture

_START = "2025-12-31T23:58:16.849Z"
_END = "2025-12-31T23:58:17.301Z"


def _sample(*, aligned=False):
    params, text = page(total=1, matched=1, excluded=0, available=1, exclude=None)
    params.update(start_time=_START, end_time=_END)
    text = text.replace(
        "-60 (UTC) to now (UTC)\n  Started: 1 minute before end time", f"{_START} (UTC) to {_END} (UTC)"
    )
    requested = log_window_delta.requested(params)
    actual = requested if aligned else tuple(x // 1000 * 1000 for x in requested)
    line = SimpleNamespace(timestamp_ms=requested[0] + 29, container="server", content=text.splitlines()[0])
    calls = [(False, ("read", 1, False, 0)), (True, ("read", 0, False, 0))]
    result = ([line], 1, False, False, 0, 0)
    return ([line], params, actual, result, calls), text


@pytest.mark.parametrize("aligned", [False, True])
def test_unchanged_page_retains_only_deltas_after_reconciliation(aligned):
    inputs, text = _sample(aligned=aligned)
    data = capture.measure(*inputs)
    info = capture.finish(data, inputs[1], text)
    assert info == {
        "check": "window",
        "start_shift_ms": 0 if aligned else -849,
        "end_shift_ms": 0 if aligned else -301,
    }
    rendered = log_observer.describe({**info, "previous": "read"})
    assert ("一致" in rendered) == aligned
    assert (("849" in rendered) and ("301" in rendered)) == (not aligned)
    assert all(value not in rendered for value in (_START, _END, "frontend", INCLUDE))
    assert text == _sample(aligned=not aligned)[1]
    for corrupted in (
        text.replace('"sequence": 0', '"sequence": 1'),
        text.replace("Showing all 1", "Showing all 2"),
        text.replace(_END, "2025-12-31T23:58:17.302Z"),
    ):
        assert corrupted != text
        with pytest.raises(ValueError):
            capture.finish(data, inputs[1], corrupted)


@pytest.mark.parametrize(
    "problem",
    [
        "no_time",
        "bypass",
        "clock",
        "container",
        "read",
        "source",
        "selection",
        "clipped",
        "binary",
        "regex",
        "multiline",
        "relative",
        "unknown_precision",
        "over_budget",
        "no_lines",
    ],
)
def test_unverified_results_are_silent(problem):
    (logs, p, w, r, reads), _ = _sample()
    if problem == "no_time":
        logs[0].timestamp_ms = None
    if problem == "bypass":
        logs[0].timestamp_ms = 0
    if problem == "clock":
        w = (w[0] + 1, w[1])
    if problem == "container":
        logs[0].container = "other"
    if problem == "read":
        reads[0] = (False, ("failed", 1, False, 1))
    if problem == "source":
        reads[1] = (True, ("unknown", 0, False, None))
    if problem == "selection":
        r[0][0] = SimpleNamespace(**vars(logs[0]))
    if problem == "clipped":
        r = ([], 1, *r[2:])
    if problem == "binary":
        logs[0].content = b"x"
    if problem == "regex":
        p["filter"] = ".*"
    if problem == "multiline":
        logs[0].content += "\nmore"
    if problem == "relative":
        p["start_time"] = "-60"
    if problem == "unknown_precision":
        p["end_time"] = _END.replace(".301", ".301001")
    if problem == "over_budget":
        logs[0].content += "x" * 500
    if problem == "no_lines":
        r = ([], 0, *r[2:])
    with patch.object(capture.log_severity, "_MAX_CHARS", 100), pytest.raises(ValueError):
        capture.measure(logs, p, w, r, reads)


def test_window_note_honors_missing_previous_but_cannot_imply_retention():
    inputs, text = _sample()
    inputs[-1][1] = (True, ("failed", 0, False, 1))
    note = capture.finish(capture.measure(*inputs), inputs[1], text)
    assert "前一容器读取失败" in capture.describe({**note, "previous": "failed"})
    with pytest.raises(ValueError):
        capture.describe({**note, "previous": "read", "end_shift_ms": True})


@pytest.mark.parametrize(
    "modes",
    [
        {"window_bounds": True, "omitted_levels": True},
        {"window_bounds": 1},
        {"window_bounds": True, "current_evidence": True},
    ],
)
def test_conflicting_options_do_not_duplicate_fetch(modes):
    tool, params, _ = sample()
    response, note = log_observer.profile(fetch_pod_logs, tool, params, **modes)
    assert note is None and response is params.result and params.calls == 1
    assert tool._fetch_kubectl_logs.call_count == 2
