"""Issue-ordered comparisons. A line count is not a promise of transport or retention."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from test_drift_route_checks import _messages
from test_drift_verified_prompt import _boundaries
from test_log_funnel import page as make_page
from test_route_counts import END, POD, START, empty, success

from scripts import drift_log_limit_replay as replay
from triage import decision_log_limits as limits
from triage import drift_prompt, log_funnel


def _one():
    return _messages(success(three=True, matched=101, available=85))[:-1]


def _joint():
    h = _messages(success(matched=101, available=85), success(matched=91, available=79))
    reqs = [m["tool_calls"][0] for m in h[:-1:2]]
    for req in reqs:
        req["type"] = "function"
    return [
        {"role": "user", "content": "private"},
        {"role": "assistant", "tool_calls": reqs},
        h[3],
        h[1],
        h[-1],
    ]


@pytest.mark.parametrize(
    "cap,expected",
    [
        (None, [1, 2]),
        (78, []),
        (79, [2]),
        (84, [2]),
        (85, [1, 2]),
        (90, [1, 2]),
        (91, [1]),
        (100, [1]),
        (101, []),
    ],
)
def test_pending_line_cap_does_not_change_what_was_already_seen(cap, expected):
    h = _joint()
    before = deepcopy(h)
    result = limits.review(h[:-1], budget=cap)
    assert [p["issued"] for p in result["pages"]] == expected
    assert result["through_turn"] == 1 and result["budget"] == cap
    assert h == before and not any(
        word in str(result) for word in (POD, START, END, "private", "http.req", "tool_call_id", "frontend")
    )


def test_exact_origin_minimum_and_display_count_are_separate():
    [entry] = limits.review(_one(), budget=100)["pages"]
    note = entry.pop("note")
    assert entry == {
        "turn": 1,
        "visible_from": 2,
        "issued": 1,
        "shown": 1,
        "available": 85,
        "matched": 101,
        "omitted": 84,
    }
    assert "至少需 85" in note and "省略 84" in note and "留存" in note
    assert "实际重查" in note


def test_observer_bound_to_completed_batch_never_mutates_history_or_first_findings():
    h = _joint()
    actor, rows, _ = next(_boundaries(h))
    first = actor.first_verified
    before = deepcopy(rows)
    read = actor.log_limit_checks
    seen = read(rows, compacted=False, budget=100)
    assert seen == limits.review(rows, budget=100)
    seen["pages"].clear()
    assert read(rows, compacted=False, budget=100)["pages"]
    assert first == actor.first_verified and rows == before
    assert read(rows, compacted=True) is None and read(rows[:-1], compacted=False) is None
    assert read(rows, compacted=False, budget=True) is None
    rows[1]["tool_calls"].reverse()
    assert read(rows, compacted=False) is None


@pytest.mark.parametrize("budget", [0, -1, 1.0, True, False, {}, "85"])
def test_invalid_cap_is_not_unlimited(budget):
    with pytest.raises(ValueError):
        limits.review(_one(), budget=budget)


def test_earlier_crossing_does_not_reappear_after_next_batch():
    h = _messages(success(three=True, matched=101, available=85), empty())[:-1]
    assert limits.review(h[:2])["pages"]
    assert limits.review(h) == {"through_turn": 2, "budget": None, "pages": []}
    with pytest.raises(ValueError):
        limits.review(h[:-1])


@pytest.mark.parametrize(
    "change",
    [
        "no_data",
        "return_code",
        "name",
        "truncated",
        "footer",
        "future",
        "relative",
        "marked",
        "echo",
        "multiple",
        "limit",
        "omitted",
    ],
)
def test_unverified_displays_are_not_line_recommendations(change):
    h = _one()
    req = h[0]["tool_calls"][0]["function"]
    msg = h[1]
    text = msg["content"]
    if change == "no_data":
        msg["status"] = "no_data"
    if change == "return_code":
        msg["return_code"] = 1
    if change == "name":
        msg["name"] = "unrelated"
        with pytest.raises(ValueError):
            limits.review(h)
        return
    if change == "truncated":
        msg["content"] = text[:-12]
    if change == "footer":
        msg["content"] = text.replace("101 logs", "108 logs")
    if change == "future":
        at = "2026-01-01T00:01:00Z"
        req["arguments"] = req["arguments"].replace(END, at)
        msg["content"] = text.replace(END, at)
    if change == "relative":
        args, data = make_page(exclude=None)
        assert log_funnel.visible_totals(args, data)
        h = _messages(("success", args, data))[:-1]
    if change == "marked":
        msg["content"] = text + "\n" + drift_prompt._MARK
        with pytest.raises(ValueError):
            limits.review(h)
        return
    if change == "echo":
        msg["content"] = text.replace(POD, "other", 1)
    if change == "multiple":
        msg["content"] = text.replace(
            "Total logs found", "- Container(s): Multiple containers\nTotal logs found"
        )
    if change == "limit":
        req["arguments"] = req["arguments"].replace('"limit": 1', '"limit": 2')
        msg["content"] = text.replace('"limit": 1', '"limit": 2')
    if change == "omitted":
        msg["content"] = text.replace("84 omitted", "83 omitted")
    assert limits.review(h)["pages"] == []


@pytest.mark.parametrize(
    "page",
    [
        success(matched=20, available=20),
        success(available=1),
        empty(),
    ],
)
def test_fully_shown_no_time_difference_and_unsupported_filters(page):
    assert not limits.review(_messages(page)[:-1])["pages"]


@pytest.mark.parametrize(
    "include,exclude", [(None, None), ("private-pattern", "other"), ("private-pattern", None)]
)
def test_formatter_consistent_controls_on_the_same_absolute_window(include, exclude):
    args, data = make_page(include=include, exclude=exclude)
    args.update(start_time=START, end_time=END)
    data = data.replace(
        "-60 (UTC) to now (UTC)\n  Started: 1 minute before end time", f"{START} (UTC) to {END} (UTC)"
    )
    assert log_funnel.visible_totals(args, data)
    h = _messages(("success", args, data))[:-1]
    assert bool(limits.review(h)["pages"]) == bool(include and not exclude)


@pytest.mark.parametrize(
    "term,accepted",
    [("NEVERFOUND", False), ("notthere|absent", False), ("post", True), ("absent|POST", True)],
)
def test_literal_mismatch_vetoes_an_otherwise_plausible_count(term, accepted):
    h = _messages(success(term=term, matched=101, available=85))[:-1]
    assert bool(limits.review(h)["pages"]) == accepted


def test_independent_clock_accepts_crlf_and_rejects_one_ns_past_execution():
    _, args, data = success()
    data = ("- Query executed at: 2024-01-01T00:00:00Z (UTC)\n" + data).replace("\n", "\r\n")
    assert replay._closed(data, args)
    args["end_time"] = "2026-01-01T00:00:00.000000001Z"
    assert not replay._closed(data, args)


def test_omitted_null_can_be_added_by_the_echo_but_not_dropped_from_the_request():
    h = _one()
    fn = h[0]["tool_calls"][0]["function"]
    args = json.loads(fn["arguments"])
    del args["exclude_filter"]
    fn["arguments"] = json.dumps(args)
    assert limits.review(h)["pages"]
    h = _one()
    h[1]["content"] = h[1]["content"].replace(', "exclude_filter": null', "")
    assert not limits.review(h)["pages"]


def test_separate_footer_reader_rejects_a_one_row_difference():
    _, _, data = success(matched=101, available=85)
    page = {"matched": 101, "shown": 1, "available": 85, "omitted": 84}
    replay._independent(data, page)
    for k, value in page.items():
        with pytest.raises(ValueError):
            replay._independent(data, {**page, k: value + 1})
