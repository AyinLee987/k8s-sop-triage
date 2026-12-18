"""Compare occurrence counts with independent ordered subsets. No cluster or SDK."""

import json
from copy import copy
from itertools import product
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from test_log_funnel import POD as FRONTEND
from test_log_funnel import page
from test_log_observer import fetch_pod_logs, sample
from test_log_stages import page as empty

from triage import log_exclusion_capture as capture
from triage import log_observer, log_preview

_POD = "recommendationservice-private"
_WINDOW = (1_800_000_000_000, 1_800_000_060_000)
_EVENT = json.dumps(
    {
        "timestamp": 1800000042,
        "severity": "INFO",
        "taskName": None,
        "name": "recommendationservice-server",
        "message": "[Recv ListRecommendations] product_ids=['ABCDEF1234']",
    }
)
_TYPES = {
    "e": _EVENT,
    "x": "private NullPointerException",
    "y": "ready",
    "m": "no match",
}


def _row(content, stamp=_WINDOW[0]):
    return SimpleNamespace(
        content=content, timestamp_ms=stamp, container=_POD + "/server"
    )


def _inputs(keys="ey", *, limit=1):
    rows = [_row(_TYPES[key]) for key in keys]
    params = empty(filter="message|private|ready", limit=limit, pod_name=_POD)[0]
    surviving = [row for row, key in zip(rows, keys, strict=True) if key == "y"]
    result = (
        surviving[-limit:] if limit else surviving,
        len(surviving),
        False,
        False,
        keys.count("m"),
        keys.count("x") + keys.count("e"),
    )
    reads = [(True, ("read", 0, False, 0)), (False, ("read", len(rows), False, 0))]
    return rows, params, _WINDOW, result, reads


def test_equal_times_identical_rows_and_display_caps_preserve_occurrence_order():
    for keys in product(_TYPES, repeat=4):
        if not ({"x", "e"} & set(keys)):
            continue
        for limit in (None, 1, 2, 4):
            result = capture.measure(*_inputs(keys, limit=limit))
            selected = [i for i, key in enumerate(keys) if key != "m"]
            originally = [i for i in selected if keys[i] == "y"]
            before = set(originally[-(limit or 4) :])
            after = set(selected[-(limit or 4) :])
            assert (
                result["inside"]
                == result["excluded"]
                == keys.count("x") + keys.count("e")
            )
            assert result["events"] == keys.count("e")
            assert result["visible_without_exclusion"] == sum(
                keys[i] == "e" for i in after
            )
            assert result["displaced"] == len(before - after)


@pytest.mark.parametrize(
    "timestamp,expected",
    [
        ("1799999999.999999999", 0),
        ("1800000000.000000000", 1),
        ("1800000060.000000000", 1),
        ("1800000060.000000001", 0),
        ("1800000060.0000000000", 0),
        ("true", 0),
        ('"1800000042"', 0),
    ],
)
def test_application_time_uses_exact_decimal_seconds_even_within_one_float_unit(
    timestamp, expected
):
    args = _inputs()
    args[0][0].content = _EVENT.replace("1800000042", timestamp)
    result = capture.measure(*args)
    assert (result["inside"], result["events"]) == (1, expected)


@pytest.mark.parametrize(
    "text",
    [
        _EVENT.replace("taskName", "unknown"),
        _EVENT.replace("INFO", "strange"),
        _EVENT.replace("recommendationservice", "other"),
        _EVENT.replace("ListRecommendations", "ListOther"),
        _EVENT.replace("ABCDEF1234", "NULL123456"),
        _EVENT.replace("null", 'null, "taskName": null'),
        _EVENT.replace("null", '"null"'),
        _EVENT.replace("null", 'null, "pod": "other"'),
        _EVENT[:-1],
        "null",
    ],
)
def test_ambiguous_or_unrecognized_rows_do_not_count_as_events(text):
    args = _inputs()
    args[0][0].content = text
    args[1]["filter"] = None
    result = capture.measure(*args)
    assert (result["inside"], result["events"]) == (1, 0)


def test_empty_and_nonempty_require_the_same_footer_and_payload_as_the_measurement():
    for shown in (False, True):
        args = _inputs("ye" if shown else "e")
        args[1]["filter"] = None
        if shown:
            _, text = page(
                total=2, matched=2, excluded=1, available=1, limit=1, include=None
            )
            text = "ready\n" + text.partition("\n")[2].replace(FRONTEND, _POD)
        else:
            _, text = empty(1, 1, 1, filter=None, limit=1, pod_name=_POD)
        data = capture.measure(*args)
        assert "private" not in repr(data)
        result = capture.finish(data, args[1], text)
        assert (
            result["events"],
            result["visible_without_exclusion"],
            result["displaced"],
        ) == (1, 1, int(shown))
        assert set(result) == {
            "check",
            "matched",
            "excluded",
            "available",
            "shown",
            "inside",
            "events",
            "visible_without_exclusion",
            "displaced",
        }
        report = log_observer.describe(result)
        assert "消息长度" in report and "private" not in report
        for bad in (
            text.replace(_POD, _POD + "-other"),
            text.replace("Excluded: 1", "Excluded: 0"),
            log_preview.TRUNCATION_PREFIX + text,
            text.replace("ready", "new") if shown else "new" + text,
        ):
            with pytest.raises(ValueError):
                capture.finish(data, args[1], bad)


@pytest.mark.parametrize(
    "issue",
    [
        "duplicate",
        "short",
        "unknown",
        "mixed",
        "other",
        "label",
        "conflict",
        "opaque",
        "clock",
        "unsorted",
        "zero",
        "failed",
        "long",
        "many",
        "newline",
        "different",
        "fraction",
        "fallback",
        "mismatch",
        "counts",
        "text_limit",
        "no_window",
    ],
)
def test_decline_unverified_sources_or_selection(issue, monkeypatch):
    rows, params, window, result, reads = _inputs()
    if issue == "duplicate":
        rows[1] = rows[0]
    if issue == "short":
        rows[0].container = "server"
    if issue == "unknown":
        reads[1] = (False, ("unknown", 2, False, None))
    if issue == "mixed":
        reads[1] = (False, ("read", 2, True, 0))
    if issue == "other":
        rows[1].container = "another/server"
    if issue == "label":
        rows[1].container = _POD + "/sidecar"
    if issue == "conflict":
        params["pod_name"] = _POD + "-frontend-other"
    if issue == "opaque":
        params["filter"] = ".*"
    if issue == "clock":
        window = (window[0], window[1] + 1)
    if issue == "unsorted":
        rows[0].timestamp_ms += 1
    if issue == "zero":
        rows[0].timestamp_ms = 0
    if issue == "failed":
        reads[0] = (True, ("failed", 0, False, 1))
    if issue == "long":
        rows[0].content += "a" * (1 << 14)
    if issue == "many":
        monkeypatch.setattr(capture.log_severity, "_MAX_ROWS", 1)
    if issue == "text_limit":
        monkeypatch.setattr(capture.log_severity, "_MAX_CHARS", len(_EVENT))
    if issue == "newline":
        rows[0].content += "\n"
    if issue == "different":
        result[0][0] = copy(rows[1])
    if issue == "fraction":
        params.update(
            start_time="2027-01-15T08:00:00.001Z", end_time="2027-01-15T08:01:00Z"
        )
    if issue == "fallback":
        result = (*result[:3], True, *result[4:])
    if issue == "mismatch":
        result = (*result[:-1], 2)
    if issue == "counts":
        reads[0] = (True, ("read", 1, False, 0))
    if issue == "no_window":
        params["start_time"] = window = None
    with pytest.raises(ValueError):
        capture.measure(rows, params, window, result, reads)


@pytest.mark.parametrize(
    "other", ["payment_entries", "cart_pairs", "omitted_levels", None]
)
def test_observation_failure_and_incompatible_modes_preserve_one_fetch(other):
    tool, params, _ = sample()
    options = {other: True} if other else {}
    with patch.object(capture, "measure", side_effect=RuntimeError) as measure:
        result, note = log_observer.profile(
            fetch_pod_logs, tool, params, excluded_events=True, **options
        )
        assert measure.call_count == int(not other)
    assert result is params.result and note is None and params.calls == 1
    assert tool._fetch_kubectl_logs.call_count == 2
