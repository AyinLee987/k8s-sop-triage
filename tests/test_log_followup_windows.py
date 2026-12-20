"""Only display checks on follow-ups can use the pinned offset or long-lookback format."""

import json

import pytest
from test_decision_filters import _checks, _later, _messages, _origin
from test_decision_log_time import _time
from test_drift_prefix_logs import _later as _page
from test_drift_prefix_logs import _trace
from test_incident_drift_evidence import _history, _links
from test_incident_drift_later import _TITLE, _render
from test_log_followup_defaults import _omit
from test_tool_localization_query import _raw

from scripts import drift_followup
from triage import decision_recovery, log_funnel, log_pages, log_preview, tool_evidence

_LEFT = "2025-01-01T08:00:00.100+08:00"
_RIGHT = "2025-01-01T08:01:03+08:00"


def _window(start=_LEFT, end=_RIGHT):
    page = _page(start_time=start, end_time=end)
    result = page["result"]
    result["data"] = result["data"].replace("to None (UTC)", "to now (UTC)")
    return page


@pytest.mark.parametrize(
    "start,end",
    [
        (_LEFT, _RIGHT),
        (_LEFT, None),
        (_LEFT, "2025-01-01T00:01:03Z"),
        ("2025-01-01T00:00:00.100Z", _RIGHT),
        ("-86401", None),
        ("-604800", None),
        ("-604801", None),
        ("-999999999", None),
    ],
)
def test_after_time_error_new_display_does_not_extend_citations_or_argument_repair(start, end):
    item = _window(start, end)
    record = _history([_time()], [item], [_page()])
    [page], _ = _links(record)
    assert page["issued"] == 2 and page["first_text"] and page["first_rows"]
    output = item["result"]
    params = output["params"]
    body = output["data"]
    _, footer = log_preview.split_output(body)
    assert not log_pages._time_bounds(params, footer, require_closed=False)
    assert not log_funnel.visible_totals(params, body)
    assert not log_funnel._formatted_totals(params, body)
    assert not decision_recovery._visible_rows(params, record["messages"][5])


@pytest.mark.parametrize(
    "start,end",
    [
        ("2025-01-01T00:02:00+01:00", "2024-12-31T22:59:00Z"),
        (_RIGHT, _LEFT),
        (_RIGHT, _RIGHT),
        (_LEFT, "2025-01-01T08:03:00+08:00"),
        ("2025-01-01T08:02:00+08:00", None),
        ("2025-01-01T08:03:00+08:00", None),
        ("2025-01-01T08:00:00-00:00", None),
        ("2025-01-01T08:00:00+14:01", None),
        ("-604800", _RIGHT),
        ("-1000000000", None),
        ("-0604800", None),
        ("-86401", "-30"),
    ],
)
def test_unsupported_clock_shapes_do_not_gain_evidence(start, end):
    h = _raw([_time()], [_window(start, end)], [_page()])["messages"]
    [page] = _trace(h)
    assert page["issued"] == 3


@pytest.mark.parametrize(
    "before,after",
    [
        (_LEFT, "2025-01-01T00:00:00.100Z"),
        ("+08:00 (UTC)", "+07:00 (UTC)"),
        ("+08:00 (UTC)", "+08:00 (PST)"),
        ("- Log time range:", "- Log time range: other\n- Log time range:"),
        ("- Query executed at:", "- Query executed at: 2025-01-01T00:02:01Z (UTC)\n- Query executed at:"),
        ("Showing all 1 logs", "Showing all 2 logs"),
    ],
)
def test_time_label_and_counters_must_still_match_exactly(before, after):
    item = _window()
    output = item["result"]
    assert before in output["data"]
    output["data"] = output["data"].replace(before, after, 1)
    assert not _trace(_raw([_time()], [item])["messages"])


@pytest.mark.parametrize("start,end", [(_LEFT, _RIGHT), ("-604800", None), ("-300", _RIGHT)])
@pytest.mark.parametrize("fault", ["none", "archive", "echo"])
def test_new_times_never_accept_the_short_exclusion_echo(tmp_path, start, end, fault):
    raw = _history([_time()], [_window(start, end)])
    h = raw["messages"]
    _omit(h[4], ("exclude_filter",))
    if fault == "archive":
        del raw["tool_calls"][0]["result"]["params"]["exclude_filter"]
    if fault == "echo":
        _, sep, body = h[5]["content"].partition(tool_evidence._END)
        assert sep
        h[5]["content"] = tool_evidence._ECHO + h[4]["tool_calls"][0]["function"]["arguments"] + sep + body
    assert bool(_trace(h)) == (fault != "echo")
    text = _render(tmp_path, raw)
    assert (_TITLE in text) == (fault == "none")
    assert "先核对第 1 轮" in text


@pytest.mark.parametrize(
    "start,end", [(_LEFT, _RIGHT), ("-86401", None), ("-604800", None), ("-300", _RIGHT)]
)
def test_contradiction_keeps_the_first_visible_rows_and_independent_echo_check(start, end):
    status, (params, body) = _later()
    params.update(start_time=start, end_time=end)
    body = body.replace("-60 (UTC) to now (UTC)", f"{start} (UTC) to {end or 'now'} (UTC)")
    body = body.replace("  Started: 1 minute before end time\n", "")
    h = _messages(_origin(), (status, (params, body)), _later())
    [check] = _checks(h)
    assert check["first_rows"] == check["first_match"] == [2]
    reply = h[3]
    _, sep, rest = reply["content"].partition(tool_evidence._END)
    assert sep
    reply["content"] = tool_evidence._ECHO + json.dumps(params | {"limit": 2}) + sep + rest
    [check] = _checks(h)
    assert check["first_query"] == [2] and check["first_rows"] == [3]


def test_an_unsupported_regular_expression_does_not_break_general_receipt_binding():
    page = _page(start_time="-604801", end_time=None, filter="private.*other text")
    result = page["result"]
    result["data"] = result["data"].replace("to None (UTC)", "to now (UTC)")
    raw = _history([_time()], [page])
    h = raw["messages"]
    _omit(h[4], ("exclude_filter",))
    assert not _trace(h)
    record = {"rows": [{"issued": 1, "peers": [{"issued": 2}]}]}
    drift_followup.bind(h, raw["tool_calls"], record)
    assert record["rows"][0]["peers"] == [{"issued": 2, "archive": 1}]
