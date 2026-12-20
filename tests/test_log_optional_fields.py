"""A later fully explicit retry must not displace a verified first page with omitted options."""

import json
from copy import deepcopy

import pytest
from test_decision_filters import _checks, _later, _messages, _origin
from test_decision_log_time import _time
from test_drift_prefix_logs import _trace
from test_incident_drift_evidence import _history, _links
from test_incident_drift_later import _TITLE, _render
from test_log_followup_defaults import _omit
from test_log_funnel import INCLUDE, POD
from test_trajectory_cost import result

from triage import tool_evidence

_ALL = ("start_time", "end_time", "limit", "filter", "exclude_filter")


def _later_page(relative=False):
    return _later(window=relative, limit=None, total=1, available=1)


def _raw(relative=False):
    origin = dict.fromkeys(_ALL) | {"namespace": "boutique", "pod_name": POD, "end_time": "null"}
    _, (params, body) = _later_page(relative)
    return _history([_time(origin)], [result(params=params, body=body)], [result(params=params, body=body)])


@pytest.mark.parametrize("keys", [("start_time",), ("end_time",), ("limit",), _ALL[1:], _ALL])
def test_pending_query_is_not_a_page_and_first_page_is_not_displaced(keys):
    later = _later_page("start_time" not in keys)
    h = _messages(_origin(), later, deepcopy(later))
    _omit(h[2], keys)
    [pending] = _checks(h[:3])
    assert pending["first_query"] == [2] and pending["first_rows"] == []
    [check] = _checks(h)
    assert check["first_query"] == check["first_rows"] == check["first_match"] == [2]
    assert check["later"][0]["window"] == ("removed" if "start_time" in keys else "rolling")
    assert [p["page"]["visible_from"] for p in check["later"]] == [3, 4]


@pytest.mark.parametrize("keys", [("start_time",), ("end_time",), ("limit",), _ALL[1:], _ALL])
def test_binding_uses_full_echoes_and_keeps_original_shapes(tmp_path, keys):
    raw = _raw("start_time" not in keys)
    h = raw["messages"]
    _omit(h[2], ("start_time", "limit", "filter", "exclude_filter"))
    _omit(h[4], keys)
    assert not _trace(h[:5])
    [page], _ = _links(raw)
    assert page["issued"] == page["archive"] == 2
    assert page["before"] == {"start_time": "omitted", "end_time": "literal_null"}
    assert page["after"]["end_time"] == ("omitted" if "end_time" in keys else "unset")
    assert page["first_rows"] and page["visible_from"] == 3
    text = _render(tmp_path, raw)
    assert _TITLE in text and "发出 #2（归档 #2" in text
    assert INCLUDE not in text and POD not in text


@pytest.mark.parametrize("field", _ALL)
@pytest.mark.parametrize("side", ["echo", "archive"])
def test_partial_expansion_is_not_accepted(field, side, tmp_path):
    raw = _raw()
    h = raw["messages"]
    _omit(h[4], _ALL)
    params = deepcopy(raw["tool_calls"][1]["result"]["params"])
    assert params.pop(field) is None
    if side == "echo":
        _, sep, body = h[5]["content"].partition(tool_evidence._END)
        assert sep
        h[5]["content"] = tool_evidence._ECHO + json.dumps(params) + sep + body
        [later] = _trace(h)
        assert later["issued"] == 3
    else:
        raw["tool_calls"][1]["result"]["params"] = params
        text = _render(tmp_path, raw)
        assert _TITLE not in text and "先核对第 1 轮" in text


@pytest.mark.parametrize("field", ["pod_name", "namespace"])
def test_never_infer_identity(field):
    h = _messages(_origin(), _later_page())
    fn = h[2]["tool_calls"][0]["function"]
    params = json.loads(fn["arguments"])
    del params[field]
    fn["arguments"] = json.dumps(params)
    assert not _checks(h)[0]["later"]
