"""Check an optional log filter end to end, from the original request to the handoff."""

from copy import deepcopy

import pytest
from test_decision_log_time import _END, _time
from test_drift_prefix_logs import _later
from test_incident_chat import _chat, _through_receiver
from test_incident_drift_evidence import _history, _links
from test_incident_drift_later import _TITLE, _render
from test_log_followup_defaults import _omit

from scripts import incident_drift as incident
from scripts import review_queue


def _case(*keys):
    raw = _history([_time(), _time({**_END, "filter": None})], [_later(filter=None, exclude_filter=None)])
    _omit(raw["messages"][5], keys)
    return raw


@pytest.mark.parametrize("keys", [(), ("exclude_filter",), ("filter",), ("filter", "exclude_filter")])
def test_real_receiver_shows_one_later_page_for_two_distinct_time_failures(tmp_path, keys):
    raw = _case(*keys)
    before = deepcopy(raw)
    saved, text = _through_receiver(tmp_path, _chat(raw))
    assert raw == before
    assert _TITLE in text
    section = text.split(_TITLE)[1]
    assert section.count("同名 Pod 日志展示 1/1 行") == 1
    assert "发出 #3（归档 #1，第 3 轮可见）" in section
    assert "对照发出 #1 的原请求" in section and "对照发出 #2 的原请求" in section
    assert "无法确认时间覆盖" in section
    assert saved["tool_calls"] == before["tool_calls"]
    pages, _ = _links(raw)
    assert len(pages) == 2 and all(page["archive"] == 1 for page in pages)


@pytest.mark.parametrize(
    "damage",
    ["body", "status", "partial", "literal", "blank", "identity", "unexpected", "extra_text", "time"],
)
def test_conflicting_client_facts_do_not_gain_a_followup_or_hide_the_original(tmp_path, damage):
    raw = _case("filter", "exclude_filter")
    entry = review_queue.local_entry(raw)
    first = incident._addition(incident.first_tools(raw, entry), entry, "")
    assert first
    result = raw["tool_calls"][0]["result"]
    if damage == "body":
        result["data"] += "extra"
    elif damage == "status":
        result["status"] = "no_data"
    elif damage == "partial":
        del result["params"]["exclude_filter"]
    elif damage in ("literal", "blank"):
        result["params"]["filter"] = "null" if damage == "literal" else ""
    elif damage == "identity":
        result["tool_call_id"] = "other"
    elif damage == "unexpected":
        result["params"]["unknown"] = None
    elif damage == "extra_text":
        result["content"] = "alternative result"
    else:
        result["params"]["end_time"] = None
    text = _render(tmp_path, raw)
    assert _TITLE not in text
    assert first in text


def _omitted_origin():
    raw = _history(
        [_time({**_END, "filter": None, "exclude_filter": None})], [_later(filter=None, exclude_filter=None)]
    )
    _omit(raw["messages"][2], ("filter", "exclude_filter"))
    _omit(raw["messages"][4], ("filter", "exclude_filter"))
    return raw


def test_both_sides_omitted_filters_survive_handoff(tmp_path):
    raw = _omitted_origin()
    text = _render(tmp_path, raw)
    assert _TITLE in text and "原请求未设文字筛选" in text
    assert "无法确认时间覆盖" in text


@pytest.mark.parametrize(
    "change", ["error", "data", "outer_error", "echo", "partial", "extra", "status", "code", "wrong_tool"]
)
def test_an_inconsistent_time_failure_is_not_bound(change):
    raw = _omitted_origin()
    saved = raw["tool_calls"][1]
    result = saved["result"]
    if change == "error":
        result["error"] = "another failure"
    elif change == "data":
        result["data"] = "other"
    elif change == "outer_error":
        saved["error"] = "other"
    elif change == "echo":
        reply = raw["messages"][3]
        reply["content"] = reply["content"].replace('"filter": null', '"filter": ""')
        assert '"filter": ""' in reply["content"]
    elif change == "partial":
        del result["params"]["exclude_filter"]
    elif change == "extra":
        result["params"]["other"] = None
    elif change == "status":
        result["status"] = "success"
    elif change == "code":
        result["return_code"] = False
    else:
        result["name"] = "another_tool"
    with pytest.raises(ValueError):
        incident._receipts(raw["messages"], raw["tool_calls"], {1, 2})
