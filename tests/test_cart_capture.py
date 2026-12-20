"""Private log counters on synthetic events. No historical data, model or cluster."""

import json
from copy import copy
from types import SimpleNamespace

import pytest
from test_cart_rpc_rejection import CALLS, CONVERT, PRIVATE, _pair
from test_log_funnel import page
from test_visible_failures import REQ, STAMP

from triage import cart_capture as capture
from triage import log_observer, log_severity, log_time


def _case(*values, limit=1, matched=1, include="request complete", window=None):
    rows = [
        SimpleNamespace(content=json.dumps(value, separators=(",", ":")), container="server", timestamp_ms=i)
        for i, value in enumerate(values, 1000)
    ]
    params, template = page(
        total=len(rows),
        matched=matched,
        excluded=0,
        available=matched,
        include=include,
        exclude=None,
        limit=limit,
        window=window is not None,
    )
    shown = rows[-min(matched, limit) :]
    text = "\n".join([*(row.content for row in shown), template.split("\n", len(shown))[-1]])
    reads = [(True, ("read", 0, False, 0)), (False, ("read", len(rows), False, 0))]
    result = (shown, matched, False, False, len(rows) - matched, 0)
    return (rows, params, window, result, reads), text


@pytest.mark.parametrize("reason,site", [(_pair()[0]["error"], CALLS[0]), (CONVERT, CALLS[2])])
def test_private_count_uses_original_identity_and_discards_private_details(reason, site):
    case, text = _case(*_pair(reason))
    data = capture.measure(*case)
    note = capture.finish(data, case[1], text)
    assert note == {"check": "cart_pairs", "targets": 1, "paired": {site: 1}}
    description = log_observer.describe(note)
    assert site in description and "调用方" in description
    for secret in (PRIVATE, "private-browser", "frontend-test-private", STAMP, "Unavailable"):
        assert secret not in description + str(data) + str(note)
    with pytest.raises(ValueError):
        capture.finish(data, case[1], text.replace(PRIVATE, "new"))
    with pytest.raises(ValueError):
        capture.finish(data, case[1], text.replace("before filtering: 2", "before filtering: 3"))


def test_omitted_completion_is_not_a_target_and_partial_match_is_not_full():
    err, done = _pair()
    other = {**done, REQ: "other"}
    case, _ = _case(err, done, other, matched=2)
    assert capture.measure(*case) is None
    case, text = _case(err, done, other, matched=2, limit=3)
    assert capture.finish(capture.measure(*case), case[1], text) == {
        "check": "cart_pairs",
        "targets": 2,
        "paired": {CALLS[0]: 1},
    }


@pytest.mark.parametrize(
    "read",
    [
        ("read", 1, False, 0),
        ("unknown", 0, False, None),
        ("failed", 0, False, None),
        ("failed", 0, False, 0),
        ("failed", 0, False, True),
        ("failed", 1, False, 1),
        ("failed", 0, True, 1),
        ("unknown", 0, False, 1),
        ("read", 0, False, 1),
        ("read", 0, True, 0),
        ("read", False, False, 0),
        ("read", 0, False, False),
    ],
)
def test_requires_an_unambiguous_empty_previous_result(read):
    case, _ = _case(*_pair())
    case[-1][0] = (True, read)
    with pytest.raises(ValueError):
        capture.measure(*case)


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("code", [1, 2, -9])
def test_explicit_previous_failure_does_not_discard_verified_current_evidence(code, reverse):
    case, text = _case(*_pair())
    case[-1][0] = (True, ("failed", 0, False, code))
    if reverse:
        case[-1].reverse()
    note = capture.finish(capture.measure(*case), case[1], text)
    assert note == {"check": "cart_pairs", "targets": 1, "paired": {CALLS[0]: 1}, "previous": "failed"}
    warning = log_observer.describe(note)
    assert "当前容器" in warning and "读取失败" in warning and "无法确认" in warning
    assert PRIVATE not in warning and "不存在" not in warning


@pytest.mark.parametrize("damage", ["repeat_previous", "repeat_current", "short", "failed", "mixed"])
def test_unknown_or_incomplete_current_read_cannot_use_the_previous_failure_path(damage):
    case, _ = _case(*_pair())
    reads = case[-1]
    reads[0] = (True, ("failed", 0, False, 1))
    if damage == "repeat_previous":
        reads[1] = reads[0]
    elif damage == "repeat_current":
        reads[0] = reads[1]
    elif damage == "short":
        reads[1] = (False, ("read", 1, False, 0))
    elif damage == "failed":
        reads[1] = (False, ("failed", 2, False, 1))
    else:
        reads[1] = (False, ("read", 2, True, 0))
    with pytest.raises(ValueError):
        capture.measure(*case)


@pytest.mark.parametrize(
    "change",
    [
        {"container": "other"},
        {"timestamp_ms": 0},
        {"timestamp_ms": True},
        {"timestamp_ms": 1002},
        {"content": "x\ny"},
        {"content": "[" * 33},
        {"content": "x" * (log_severity._MAX_LINE + 1)},
    ],
)
def test_refuse_ambiguous_row(change):
    case, _ = _case(*_pair())
    vars(case[0][0]).update(change)
    with pytest.raises(ValueError):
        capture.measure(*case)


@pytest.mark.parametrize("field", ["_MAX_CHARS", "_MAX_ROWS"])
def test_input_is_bounded_as_a_whole(monkeypatch, field):
    case, _ = _case(*_pair())
    monkeypatch.setattr(log_severity, field, 1)
    with pytest.raises(ValueError):
        capture.measure(*case)


@pytest.mark.parametrize(
    "change",
    [
        {"hostname": "other"},
        {"session": "other"},
        {REQ: "different"},
        {"time": STAMP + "041Z"},
        {"error": "unknown"},
    ],
)
def test_unusable_error_never_supplies_a_pair(change):
    err, done = _pair()
    case, _ = _case({**err, **change}, done)
    assert capture.measure(*case) is None


@pytest.mark.parametrize(
    "stamp,reverse,expected", [("040", False, True), ("044", False, False), ("040", True, False)]
)
def test_request_start_can_veto_by_either_clock_or_position(stamp, reverse, expected):
    err, done = _pair()
    start = {**err, "message": "request started", "timestamp": STAMP + stamp + "Z"}
    del start["error"]
    case, _ = _case(*([err, start] if reverse else [start, err]), done)
    assert bool(capture.measure(*case)) is expected


def test_identical_error_or_start_repeated_within_one_stream_vetoes_pair():
    err, done = _pair()
    for marker in (err, {**err, "message": "request started"}):
        case, _ = _case(marker, marker, err, done)
        assert capture.measure(*case) is None


@pytest.mark.parametrize("relative", [False, True])
@pytest.mark.parametrize("mismatch", ["none", "app", "container", "both"])
def test_both_clocks_must_be_in_the_same_inclusive_window(relative, mismatch):
    err, done = _pair()
    first = STAMP + "041Z"
    start = log_time.timestamp_ns(first) // 1_000_000
    window = (start, start + 60_000)
    if mismatch in ("app", "both"):
        err["timestamp"] = STAMP + "040999999Z"
    case, _ = _case(err, done, window=window)
    rows, params = case[:2]
    rows[0].timestamp_ms = start - int(mismatch in ("container", "both"))
    rows[1].timestamp_ms = start + 1
    if not relative:
        params.update(start_time=first, end_time="2026-01-02T14:02:00.041Z")
    assert bool(capture.measure(*case)) is (mismatch == "none")
    with pytest.raises(ValueError):
        capture.measure(rows, params, (window[0], window[1] - 1), *case[3:])


@pytest.mark.parametrize("include", ["request complete", '"http.resp.status":500'])
def test_extra_match_lost_to_display_cap_is_not_lost_to_include(include):
    err, done = _pair()
    if include == "request complete":
        err["error"] += " request complete"
    else:
        err["httpXrespXstatus"] = 500
    case, _ = _case(err, done, matched=2, include=include)
    with pytest.raises(ValueError):
        capture.measure(*case)


@pytest.mark.parametrize("damage", ["identity", "fallback", "exclude", "unsupported", "pod", "removed"])
def test_require_supported_filter_and_exact_original_call(damage):
    case, _ = _case(*_pair())
    rows, params, window, result, reads = case
    if damage == "identity":
        result[0][0] = copy(rows[-1])
    elif damage == "fallback":
        result = (result[0], 1, True, False, 1, 0)
    elif damage == "exclude":
        params["exclude_filter"] = "noise"
    elif damage == "unsupported":
        params["filter"] = ".*complete"
    elif damage == "pod":
        params["pod_name"] = "checkoutservice-test"
    elif damage == "removed":
        result = (result[0], 1, False, False, 0, 0)
    with pytest.raises(ValueError):
        capture.measure(rows, params, window, result, reads)


def test_ambiguous_profile_selection_preserves_exactly_one_original_dispatch():
    calls = []
    sent = object()

    def fetch(tool, params):
        calls.append((tool, params))
        return sent

    assert log_observer.profile(fetch, 1, 2, omitted_levels=True, cart_pairs=True) == (sent, None)
    assert calls == [(1, 2)]
