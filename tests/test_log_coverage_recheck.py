"""A later full display is context for a missing row, never evidence of what that row said."""

import json
from copy import deepcopy

import pytest
from test_log_funnel import INCLUDE, POD, STAMP, page

from scripts import log_coverage_pair as pair
from triage import log_coverage, timeline_notes, trajectory, wording


def sample(cap=1, *, stamp=STAMP, start="-60", other=False):
    args, body = page(total=2, include=None, exclude=None, limit=cap, available=2, matched=2, excluded=0)
    args["start_time"] = start
    body = body.replace(STAMP, stamp).replace("-60 (UTC)", start + " (UTC)")
    if other:
        body = body.replace(INCLUDE, "another private value")
    return args, "success", body


def observe(raw):
    old = deepcopy(raw)
    trace = trajectory.review(raw)
    view = log_coverage.inspect(raw, trace)
    (item,) = view["items"]
    (reference,) = item["pages"]
    assert reference["omitted"] == 1 and reference["visible_from"] == 2
    assert not wording.plan(raw, trace, None, view, None)
    assert raw == old
    card = timeline_notes._subset(view, item, {})
    text = log_coverage.markdown(view)
    for private in (POD, INCLUDE, STAMP, "another private value", "synthetic-", "UTC"):
        assert private not in text + json.dumps([view, card], ensure_ascii=False)
    return reference, card, text


@pytest.mark.parametrize("reversed_archive", [False, True])
@pytest.mark.parametrize("other", [False, True])
@pytest.mark.parametrize(
    "stamp,start,relation",
    [
        (STAMP, "-60", "same"),
        ("2026-01-01T00:00:50Z", "-120", "contains"),
        ("2026-01-01T00:01:20Z", "-120", "partial"),
        ("2026-01-01T00:02:00Z", "-120", "partial"),  # endpoints touch
        ("2026-01-01T00:02:01Z", "-120", "disjoint"),
    ],
)
def test_anchor_each_relative_interval_to_its_own_query_clock(stamp, start, relation, other, reversed_archive):
    raw = pair._trace([sample(), sample(2, stamp=stamp, start=start, other=other)])
    if reversed_archive:
        raw["tool_calls"].reverse()
    entry, card, text = observe(raw)
    first, second = (2, 1) if reversed_archive else (1, 2)
    assert entry["call"] == first
    assert entry["comparison"] == {
        "call": second,
        "visible_from": 3,
        "shown": 2,
        "interval": relation,
        "includes_visible_text": not other,
    }
    assert card["calls"] == [first, second]
    assert "省略 1 行" in text and "无法据此确认" in text
    assert log_coverage.comparison_text(entry["comparison"]) == card["cards"][1]["text"]


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("change", ["saved", "missing", "window", "clock", "clock_missing", "start"])
def test_unsupported_clock_or_unverified_archive_blocks_cross_page_use(index, change):
    raw = pair._trace([sample(), sample(2)])
    result = raw["tool_calls"][index]["result"]
    if change == "saved":
        result["data"] = "different"
    elif change == "missing":
        result.pop("data")
    else:
        old = result["data"]
        new = {
            "window": old.replace("-60 (UTC)", "-10 (UTC)"),
            "clock": old.replace(STAMP, "2026-01-01T99:01:01Z"),
            "clock_missing": old.replace("- Query executed at:", "not a query:"),
            "start": old.replace("-60 (UTC)", "0 (UTC)"),
        }[change]
        assert new != old
        reply = raw["messages"][2 * index + 1]
        reply["content"] = reply["content"].replace(old, new)
        result["data"] = new
    entry, card, text = observe(raw)
    assert "comparison" not in entry
    assert card["calls"] == [1]
    assert "后续调用" not in text


def test_first_subsequent_full_display_is_chosen_independently_of_matches():
    first, mismatch, match = sample(), sample(2, other=True), sample(2)
    raw = pair._trace([first, mismatch, match])
    entry, _, _ = observe(raw)
    assert entry["comparison"]["call"] == 2
    assert not entry["comparison"]["includes_visible_text"]


def test_request_issued_before_the_partial_page_arrived_is_not_a_recheck():
    raw = pair._trace([sample(), sample(2)])
    msgs = raw["messages"]
    msgs[0]["tool_calls"].extend(msgs[2]["tool_calls"])
    del msgs[2]
    entry, card, _ = observe(raw)
    assert "comparison" not in entry and card["calls"] == [1]
