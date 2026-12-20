"""A request may omit text filters. A displayed page still needs a matching reply."""

import json
from copy import deepcopy

import pytest
from test_decision_filters import _checks, _later, _messages, _origin
from test_decision_log_time import _time
from test_drift_prefix_logs import _later as _after_time
from test_drift_prefix_logs import _trace
from test_log_funnel import POD
from test_log_stages import page as empty
from test_tool_localization_query import _raw

from triage import holmes_io, tool_evidence

_BOTH = ("filter", "exclude_filter")


def _omit(msg, keys):
    fn = msg["tool_calls"][0]["function"]
    params = json.loads(fn["arguments"])
    for key in keys:
        assert params.pop(key) is None
    fn["arguments"] = json.dumps(params)


@pytest.mark.parametrize("keys", [("filter",), ("exclude_filter",), _BOTH])
def test_followup_after_filter_conflict_separates_query_and_reply(keys):
    h = _messages(_origin(), _later())
    _omit(h[2], keys)
    original = deepcopy(h)
    [pending] = _checks(h[:3])
    assert pending["first_query"] == [2] and not pending["first_rows"]
    assert "page" not in pending["later"][0]
    [complete] = _checks(h)
    assert complete["first_query"] == complete["first_rows"] == complete["first_match"] == [2]
    assert complete["later"][0]["filters"] == "cleared"
    assert complete["later"][0]["page"]["visible_from"] == 3
    assert holmes_io._same_json(original, h)


@pytest.mark.parametrize("keys", [("filter",), ("exclude_filter",), _BOTH])
def test_followup_after_time_error_keeps_original_field_delta(keys):
    h = _raw([_time()], [_after_time(filter=None, exclude_filter=None)])["messages"]
    _omit(h[4], keys)
    [page] = _trace(h)
    assert page["first_rows"] and page["first_text"]
    assert set(keys) <= set(page["changed"])
    assert page["visible_from"] == 3


@pytest.mark.parametrize(
    ("field", "value", "content", "accepted"),
    [
        ("filter", "null", "Null", True),
        ("filter", "null", "other", False),
        ("exclude_filter", "null", "other", True),
        ("exclude_filter", "null", "Null", False),
    ],
)
def test_missing_other_filter_does_not_silence_a_real_literal(field, value, content, accepted):
    page = _later(content, **{"include" if field == "filter" else "exclude": value})
    h = _messages(_origin(), page)
    _omit(h[2], tuple(k for k in _BOTH if k != field))
    [check] = _checks(h)
    assert check["later"][0]["filters"] == "other"
    assert check["first_rows"] == ([2] if accepted else [])


def test_followup_empty_is_not_a_recovered_page():
    h = _messages(
        _origin(), ("no_data", empty(8, 8, 0, filter=None, exclude_filter=None, pod_name=POD)), _later()
    )
    _omit(h[2], _BOTH)
    [check] = _checks(h)
    assert check["first_query"] == [2] and check["first_rows"] == [3]
    assert check["later"][0]["page"]["stage"] == "time"


def test_omitted_but_not_a_response_to_a_parallel_error():
    h = _messages(_origin(), _later(), batch=2)
    fn = h[0]["tool_calls"][1]["function"]
    _omit({"tool_calls": [{"function": fn}]}, _BOTH)
    assert not _checks(h)[0]["later"]


@pytest.mark.parametrize(
    "fault", ["partial", "blank", "literal", "truthy", "reverse", "no_limit", "no_end", "unknown"]
)
@pytest.mark.parametrize("kind", ["filter", "time"])
def test_invalid_forms_cannot_gain_rows(fault, kind):
    if kind == "time":
        h = _raw([_time()], [_after_time(filter=None, exclude_filter=None)])["messages"]
        request, reply = h[4], h[5]
    else:
        h = _messages(_origin(), _later())
        request, reply = h[2], h[3]
    fn = request["tool_calls"][0]["function"]
    full = json.loads(fn["arguments"])
    assert full["filter"] is None and full["exclude_filter"] is None
    sent = dict(full)
    if fault != "reverse":
        del sent["filter"], sent["exclude_filter"]
    if fault in ("partial", "reverse"):
        del full["exclude_filter"]
    elif fault in ("blank", "literal", "truthy"):
        full["filter"] = {"blank": "", "literal": "null", "truthy": True}[fault]
    elif fault == "no_limit":
        del sent["limit"]
    elif fault == "no_end":
        del sent["end_time"]
        # A missing end with a null echo is valid. The response cannot invent a fixed end.
        full["end_time"] = full["end_time"] or "2026-01-01T00:00:00Z"
    elif fault == "unknown":
        sent["other"] = None
    fn["arguments"] = json.dumps(sent)
    _, sep, rest = reply["content"].partition(tool_evidence._END)
    assert sep
    reply["content"] = tool_evidence._ECHO + json.dumps(full) + sep + rest
    if kind == "time":
        assert not _trace(h)
    else:
        assert not _checks(h)[0]["first_rows"]
