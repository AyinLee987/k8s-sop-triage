"""Counterexamples for the first *verifiable* displayed log page after a time error."""

import json

import pytest
from test_decision_log_time import _END, _time
from test_drift_prefix_logs import _later, _trace
from test_log_arguments import FIXED
from test_tool_localization_query import _raw

from scripts import drift_prefix_logs as logs


def _source(include):
    return _time({**_END, "filter": include, "exclude_filter": None})


@pytest.mark.parametrize("original", [None, "other text", "other.*"])
@pytest.mark.parametrize("later", ["never-in-body", "returns.*", "METADATA"])
def test_contradictory_or_uncheckable_page_cannot_claim_first_rows(original, later):
    h = _raw([_source(original)], [_later(filter=later)], [_later()])["messages"]
    [first] = _trace(h)
    assert first["issued"] == 3 and first["first_rows"]
    assert first["first_text"] == (original == "other text")
    if original == "other.*":
        assert first["test"] == "unverified" and "hits" not in first


def test_only_exclusion_can_be_filled_with_null_in_a_full_echo():
    h = _raw([_time()], [_later()])["messages"]
    fn = h[4]["tool_calls"][0]["function"]
    args = json.loads(fn["arguments"])
    assert args.pop("exclude_filter") is None
    fn["arguments"] = json.dumps(args)
    [first] = _trace(h)
    assert first["first_text"] and "exclude_filter" in first["changed"]
    args.pop("limit")
    fn["arguments"] = json.dumps(args)
    assert _trace(h) == []


def _open():
    later = _later(end_time=None)
    saved = later["result"]
    saved["data"] = saved["data"].replace("to None (UTC)", "to now (UTC)")
    return later


def test_absolute_start_with_no_end_proves_display_only():
    h = _raw([_time()], [_open()])["messages"]
    [first] = _trace(h)
    assert first["first_text"] and first["hits"] == first["shown"] == first["available"] == 1
    text = logs.describe(first)
    assert "未指定终点" in text and "绝对起止" not in text and "不能确认时间覆盖" in text
    h[5]["content"] = h[5]["content"].replace("to now (UTC)", "to " + FIXED["end_time"] + " (UTC)")
    assert _trace(h) == []


def test_blank_body_cannot_claim_observed_rows():
    later = _later(filter=None)
    output = later["result"]
    output["data"] = "    \n" + output["data"].split("\n", 1)[1]
    assert not _trace(_raw([_source(None)], [later])["messages"])


def test_wrong_echo_or_display_count_suppresses_page():
    for before, after in (("Showing all 1 logs", "Showing all 2 logs"), ("to now", "to yesterday")):
        h = _raw([_time()], [_open()])["messages"]
        assert before in h[5]["content"]
        h[5]["content"] = h[5]["content"].replace(before, after)
        assert not _trace(h)
