"""An explicit end anchors a lookback. It does not roll with the execution clock."""

import pytest
from test_decision_log_time import _END, _time
from test_drift_prefix_logs import _later, _trace
from test_incident_drift_evidence import _history, _links
from test_log_followup_windows import _RIGHT, _window
from test_tool_localization_query import _raw

from scripts import drift_prefix_logs as cli
from scripts import incident_drift
from triage import decision_recovery, log_funnel, log_stages


@pytest.mark.parametrize(
    "start, label", [("-1", "更改了回看时长"), ("-300", "沿用原回看时长"), ("-86400", "更改了回看时长")]
)
@pytest.mark.parametrize("end", [_RIGHT, "2025-01-01T00:02:00Z", "2024-12-31T19:01:03-05:00"])
def test_link_and_render_fixed_end_without_claiming_a_moving_start(start, end, label):
    source = _time({**_END, "start_time": "-300"})
    page = _window(start, end)
    raw = _history([source], [page], [_later()])
    [linked], _ = _links(raw)
    assert linked["issued"] == 2 and linked["first_rows"] and linked["first_text"]
    for text in incident_drift._render([linked]), cli.describe(linked):
        assert label in text and "从指定终点向前回看" in text
        assert "随查询时间" not in text and "时间覆盖" in text
        assert end not in text
    params = page["result"]["params"]
    assert log_stages.followup_service(params) and not log_stages._scope(params)
    assert log_funnel.visible_totals(params, page["result"]["data"], followup=True)
    assert not log_funnel.visible_totals(params, page["result"]["data"])
    assert not decision_recovery._visible_rows(params, raw["messages"][5])


@pytest.mark.parametrize(
    "start,end",
    [
        ("-300", "2025-01-01T00:02:01Z"),
        ("-300", "2025-01-01T08:02:01+08:00"),
        ("-300", "2025-01-01T00:01:03.000000001Z"),
        ("-300", "1970-01-01T00:05:00Z"),
        ("-300", "-5"),
        ("-86401", _RIGHT),
        ("-0300", _RIGHT),
        ("-0", _RIGHT),
        ("0", _RIGHT),
        (_RIGHT, "-300"),
    ],
)
def test_no_clock_clipping_inference_or_auto_inversion(start, end):
    h = _raw([_time()], [_window(start, end)], [_later()])["messages"]
    [p] = _trace(h)
    assert p["issued"] == 3


@pytest.mark.parametrize(
    "before,after",
    [
        (_RIGHT, "2025-01-01T00:01:03Z"),
        ("-300 (UTC)", "-180 (UTC)"),
        ("- Query executed at:", "- Query executed at: 2025-01-01T00:01:33Z (UTC)\n- Query executed at:"),
    ],
)
def test_footer_must_match_the_issued_format_even_at_equivalent_instants(before, after):
    item = _window("-300", _RIGHT)
    result = item["result"]
    assert before in result["data"]
    result["data"] = result["data"].replace(before, after, 1)
    assert not _trace(_raw([_time()], [item])["messages"])
