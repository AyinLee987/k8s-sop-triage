"""Synthetic single-read inputs only. No cached incidents, tool runtime or client."""

import json
from copy import copy
from types import SimpleNamespace

import pytest
from test_series_followup import _page

from scripts import series_window_repro as window
from triage import charge_capture as capture
from triage import log_observer, log_severity, log_window_delta


def _case(kinds="CCNT", limit=2):
    opts = window._params(window._PAY, window._START, window._END, limit)
    rows = []
    for line in window._payment(kinds).splitlines():
        text = line.split(" ", 2)[2]
        stamp = json.loads(text)["time"]
        rows.append(SimpleNamespace(container="server", content=text, timestamp_ms=stamp))
    shown = rows[1:][-limit:]
    result = [shown, len(rows) - 1, False, False, 0, 0]
    reads = [(True, ("read", 0, False, 0)), (False, ("read", len(rows), False, 0))]
    return rows, opts, log_window_delta.requested(opts), result, reads


def _page_body(case):
    logs, params, _, (shown, available, *_), _ = case
    _, text = _page(*[json.loads(row.content) for row in shown], omitted=available - len(shown), **params)
    # One row was removed by the time test. Preserve the source's actual total.
    text = text.replace(f"before filtering: {available}", f"before filtering: {len(logs)}").replace(
        f"Showing all {available} logs", f"Showing all {available} filtered logs"
    )
    return text


@pytest.mark.parametrize("limit", [1, 2, 3, 4, 5, 80])
def test_same_ordered_source_distinguishes_endpoint_and_applied_limit_without_copying_rows(limit):
    case = _case(limit=limit)
    before = repr(case)
    data = capture.measure(*case)
    text = _page_body(case)
    note = capture.finish(data, case[1], text)
    assert before == repr(case)
    assert note["check"] == "payment_entries"
    assert note["visible"]["endpoint"] == 1 and note["hidden"]["endpoint"] == 0
    assert note["hidden"]["inside"] == min(2, max(0, 5 - limit))
    assert note["visible"]["inside"] == 2 - note["hidden"]["inside"]
    assert sum(note["visible"].values()) == note["shown"] == min(limit, 5)
    assert sum(note["hidden"].values()) == note["omitted"] == max(0, 5 - limit)
    rendered = log_observer.describe(note)
    assert "不能据此确认订单" in rendered
    for value in ("synthetic", "server", "digest", "2025-", "hostname", "request", "pod_name"):
        assert value not in rendered + str(note)
    for damaged in (
        text.replace("synthetic", "other"),
        text.replace("before filtering: 6", "before filtering: 7"),
    ):
        with pytest.raises(ValueError):
            capture.finish(data, case[1], damaged)


def _change(row, **keys):
    row.content = json.dumps({**json.loads(row.content), **keys}, sort_keys=True)


def test_clocks_have_to_agree_on_membership_even_on_the_boundary():
    case = _case("CCCC", limit=2)
    rows, _, (start, end), _, _ = case
    rows[1].timestamp_ms = start
    _change(rows[1], time=start)
    _change(rows[2], time=start - 1)
    _change(rows[3], time=end)
    _change(rows[-1], time=end - 1)
    data = capture.measure(*case)
    assert data["counts"]["hidden"] == {"inside": 1, "endpoint": 0, "clock_conflict": 2, "other": 0}
    assert data["counts"]["visible"] == {"inside": 1, "endpoint": 0, "clock_conflict": 1, "other": 0}


def test_do_not_count_substring_hits_and_count_json_escaped_messages():
    case = _case("CCCN", limit=1)
    rows = case[0]
    rows[1].content = rows[1].content.replace("Charge", r"\u0043harge")
    _change(rows[2], pid=True)
    _change(rows[3], name="paymentservice-charge")
    _change(rows[4], message="sample PaymentService#Charge invoked with request x")
    note = capture.measure(*case)
    assert note["counts"]["hidden"] == {"inside": 1, "endpoint": 0, "clock_conflict": 0, "other": 3}


@pytest.mark.parametrize(
    "issue",
    [
        "copy",
        "reversed",
        "alias",
        "clock",
        "no_clock",
        "order",
        "time",
        "cap",
        "count",
        "nonempty_previous",
        "failed",
        "multiple",
        "sidecar",
        "other",
        "ambiguous",
        "namespace",
        "hostname",
        "filter",
        "exclude",
        "fallback",
        "counter",
        "body",
        "line",
        "depth",
        "empty",
    ],
)
def test_refuse_unverified_or_incomplete_sources(issue):
    rows, params, window_ms, result, reads = _case()
    if issue == "copy":
        result[0][-1] = copy(result[0][-1])
    if issue == "reversed":
        result[0].reverse()
    if issue == "alias":
        rows[2] = rows[1]
    if issue == "clock":
        window_ms = (window_ms[0] + 1, window_ms[1])
    if issue == "no_clock":
        rows[1].timestamp_ms = None
    if issue == "order":
        rows[2], rows[1] = rows[1], rows[2]
    if issue == "time":
        params["end_time"] = None
    if issue == "cap":
        params["limit"] = 201
    if issue == "count":
        reads[1] = (False, ("read", 2, False, 0))
    if issue == "nonempty_previous":
        reads[0] = (True, ("read", 1, False, 0))
    if issue == "failed":
        reads[0] = (True, ("failed", 0, False, 1))
    if issue == "multiple":
        reads[1] = (False, ("read", len(rows), True, 0))
    if issue == "sidecar":
        rows[1].container = "other"
    if issue == "other":
        params["pod_name"] = "checkoutservice-private"
    if issue == "ambiguous":
        params["pod_name"] = "paymentservice-frontend-x"
    if issue == "namespace":
        _change(rows[1], namespace="other")
    if issue == "hostname":
        _change(rows[1], hostname="other")
    if issue == "filter":
        params["filter"] = "Charge"
    if issue == "exclude":
        params["exclude_filter"] = "null"
    if issue == "fallback":
        result[2] = True
    if issue == "counter":
        result[1] -= 1
    if issue == "body":
        rows[1].content = '{"time":1,"time":2}'
    if issue == "line":
        _change(rows[1], message="x" * log_severity._MAX_LINE)
    if issue == "depth":
        rows[1].content = '{"a":' + "[" * 40 + "1" + "]" * 40 + "}"
    if issue == "empty":
        result[0].clear()
    with pytest.raises(ValueError):
        capture.measure(rows, params, window_ms, result, reads)


@pytest.mark.parametrize("flags", [{"cart_pairs": True}, {"omitted_levels": True}, {"payment_entries": 1}])
def test_conflicting_modes_do_not_repeat_or_intercept_a_fetch(flags):
    calls = []

    def fetch(tool, params):
        calls.append((tool, params))
        return "same"

    output = log_observer.profile(fetch, 1, 2, **{"payment_entries": True, **flags})
    assert output == ("same", None) and calls == [(1, 2)]
