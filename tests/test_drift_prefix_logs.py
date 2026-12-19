"""Compare only displayed log lines, not intended windows, event totals or caller intent."""

import json
from copy import deepcopy

import pytest
from test_decision_log_time import _END, _time
from test_log_arguments import FIXED, SECRET
from test_tool_followup_log import _page
from test_tool_localization_query import _raw
from test_trajectory_cost import result

from scripts import decision_drift as cli
from scripts import drift_prefix_logs as logs
from triage import decision_drift


def _later(**overrides):
    params = {**FIXED, **overrides}
    return result(params=params, body=_page(params), status="success")


def _trace(h):
    before = deepcopy(h)
    report = decision_drift.locate(h, compacted=False)
    assert report
    seen = logs.trace(h, report.get("time_checks", ()))
    assert h == before
    assert all(
        s not in json.dumps(seen)
        for s in (SECRET, FIXED["pod_name"], FIXED["start_time"], "private-", "tool_call_id", "boutique")
    )
    return seen


def test_only_see_a_later_page_after_its_receipt_and_retain_both_ties():
    h = _raw([_time(), _time()], [_later(), _later()])["messages"]
    assert not _trace(cli._through(h, 2))
    pages = _trace(h)
    assert [(p["prior_issued"], p["issued"]) for p in pages] == [(1, 3), (1, 4), (2, 3), (2, 4)]
    for p in pages:
        assert p["prior_visible_from"] == p["turn"] == 2 and p["visible_from"] == 3
        assert p["shown"] == p["available"] == p["hits"] == 1
        assert p["first_rows"] and p["first_text"]
        assert p["changed"] == ["end_time"] and p["test"] == "as_written"
        assert p["before"] == {"start_time": "absolute", "end_time": "literal_null"}
        assert p["after"] == {"start_time": "absolute", "end_time": "absolute"}
    h[3:5] = reversed(h[3:5])
    h[6:8] = reversed(h[6:8])
    assert _trace(h) == pages


def test_earlier_parallel_and_later_rows_have_distinct_evidence():
    case = _time({**_END, "filter": "other text"})
    miss = _later(filter=None)
    miss["result"]["data"] = miss["result"]["data"].replace("other text", "not a match")
    h = _raw([_later()], [case, _later()], [miss], [_later()], [_later()])["messages"]
    [first] = _trace(cli._through(h, 4))
    assert first["prior_issued"] == 2 and first["issued"] == 4 and first["hits"] == 0
    assert first["first_rows"] and not first["first_text"]
    x, y = _trace(h)
    assert x == first and y["issued"] == 5 and y["visible_from"] == 5
    assert y["first_text"] and not y["first_rows"] and y["hits"] == 1


@pytest.mark.parametrize("failure", ["source", "receipt", "parallel", "pod", "invalid", "no_page"])
def test_do_not_accept_a_diagnostic_or_show_data_for_the_wrong_pod(failure):
    case = _time()
    page = _later()
    if failure == "pod":
        page = _later(pod_name="shippingservice-other")
    if failure == "invalid":
        page = _time()
    batches = [[case, page]] if failure == "parallel" else [[case], [page]]
    h = _raw(*batches)["messages"]
    if failure in ("source", "receipt"):
        m = h[3 if failure == "source" else 5]
        m["content"] = m["content"].replace(FIXED["pod_name"], "unrelated", 1)
    if failure == "no_page":
        h[5]["content"] = "no data"
    assert not _trace(h)


@pytest.mark.parametrize(
    "include,exclude,predicate,test,hits",
    [
        (None, None, "none", "no_condition", None),
        (None, "private", "exclude_only", "as_written", 0),
        (None, "missing", "exclude_only", "as_written", 1),
        ("other text", "missing", "include", "as_written", 1),
        ("other text", "private", "include", "as_written", 0),
        ("other.*", None, "include", "unverified", None),
        ("null", None, "literal_null", "as_written", 0),
    ],
)
def test_text_condition_meaning_is_preserved(include, exclude, predicate, test, hits):
    a = _time({**_END, "filter": include, "exclude_filter": exclude})
    [p] = _trace(_raw([a], [_later()])["messages"])
    assert (p["predicate"], p["test"], p.get("hits")) == (predicate, test, hits)
    assert p["first_text"] == bool(hits)


def test_omitted_and_unset_are_not_interchangeable():
    a = _END.copy()
    del a["start_time"]
    [p] = _trace(_raw([_time(a)], [_later()])["messages"])
    assert p["before"]["start_time"] == "omitted"
    assert p["changed"] == ["end_time", "start_time"]
