"""The optional observer counts eligible hidden occurrences, never raw text or excluded rows."""

from copy import copy
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from test_log_funnel import page
from test_log_observer import fetch_pod_logs, sample

from triage import log_level_capture as capture
from triage import log_observer, log_preview

LOW = '{"level":"info","message":"private ERROR"}'
HIGH = '{"level":"error","message":"private"}'


def source(*contents):
    params, text = page(
        total=len(contents),
        matched=len(contents),
        available=len(contents),
        excluded=0,
        limit=1,
        include=None,
        exclude=None,
        window=False,
    )
    rows = [SimpleNamespace(content=s, timestamp_ms=100, container="server") for s in contents]
    result = ([rows[-1]], len(rows), False, False, 0, 0)
    reads = [(True, ("read", 0, False, 0)), (False, ("read", len(rows), False, 0))]
    return rows, params, None, result, reads, contents[-1] + "\n" + text.partition("\n")[2]


def test_duplicate_occurrences_and_last_row_identity_are_both_required():
    *args, text = source(LOW, HIGH, LOW)
    data = capture.measure(*args)
    assert capture.finish(data, args[1], text) == {
        "check": "levels",
        "available": 3,
        "shown": 1,
        "omitted": 2,
        "levels": {"alert": 1, "other": 1, "unknown": 0, "hint": True},
    }
    for wrong in (args[0][0], copy(args[0][-1])):
        args[3][0][0] = wrong
        with pytest.raises(ValueError):
            capture.measure(*args)


def test_only_displayed_body_digest_is_transient_and_footer_counters_must_agree():
    *args, text = source(LOW, HIGH)
    data = capture.measure(*args)
    assert b"private" not in repr(data).encode()
    for changed in (
        text.replace(HIGH, LOW),
        text.replace("2 filtered", "3 filtered"),
        log_preview.TRUNCATION_PREFIX + text,
    ):
        with pytest.raises(ValueError):
            capture.finish(data, args[1], changed)


@pytest.mark.parametrize(
    "issue",
    [
        "missing",
        "unsorted",
        "container",
        "failed",
        "mixed",
        "wrong_target",
        "unknown_type",
        "opaque",
        "fallback",
        "bad_text",
        "future",
        "clock",
        "counter",
        "over_limit",
    ],
)
def test_inconsistent_or_unsupported_inputs_never_yield_hint(issue, monkeypatch):
    rows, params, window, result, reads, _ = source(HIGH, LOW)
    if issue == "missing":
        rows[0].timestamp_ms = None
    if issue == "unsorted":
        rows[0].timestamp_ms = 101
    if issue == "container":
        rows[0].container = "other"
    if issue == "failed":
        reads[0] = (True, ("failed", 0, False, 1))
    if issue == "mixed":
        reads[1] = (False, ("read", 2, True, 0))
    if issue == "wrong_target":
        params["pod_name"] = "frontend-cartservice-other"
    if issue == "unknown_type":
        rows[0].timestamp_ms = True
    if issue == "opaque":
        params["filter"] = ".*"
    if issue == "fallback":
        result = (result[0], 2, True, False, 0, 0)
    if issue == "bad_text":
        rows[0].content += "\n"
    if issue == "future":
        params["start_time"], window = "-1", (101, 1101)
    if issue == "clock":
        params["start_time"], window = "-1", (1, 999)
    if issue == "counter":
        params["filter"] = "missing"
    if issue == "over_limit":
        monkeypatch.setattr(capture.log_severity, "_MAX_CHARS", 1)
    with pytest.raises(ValueError):
        capture.measure(rows, params, window, result, reads)


def test_bad_measurement_never_changes_reply_or_repeats_fetch():
    tool, params, _ = sample()
    with patch.object(capture, "measure", side_effect=RuntimeError) as failed:
        answer, note = log_observer.profile(fetch_pod_logs, tool, params, omitted_levels=True)
    assert answer is params.result and note is None and failed.call_count == 1
    assert tool._fetch_kubectl_logs.call_count == 2 and params.calls == 1
