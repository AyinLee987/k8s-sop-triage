"""A later page for the same named target need not be a response to a bad query."""

import json
from copy import deepcopy

import pytest
from test_decision_log_time import _time
from test_log_funnel import POD, page
from test_log_stages import page as empty
from test_tool_localization_query import _raw
from test_trajectory_cost import SECRET, result

from scripts import drift_sources as audit

_PARAMS = page(include=None, exclude=None)[0]
_BAD = {**_PARAMS, "end_time": "null"}


def _read(*, limit=1, other=False):
    params, body = page(include=None, exclude=None, limit=limit)
    if other:
        params["pod_name"] = "frontend-another"
        body = body.replace(POD, params["pod_name"])
    return result(body=body, params=params)


def _inspect(h):
    before = deepcopy(h)
    row = audit.inspect(h)
    assert h == before
    assert row["actions"] == []
    private = (POD, SECRET, "private", "namespace", "tool_call_id", "Unknown string format")
    assert not any(s in json.dumps(row) for s in private)
    return row["time_actions"], audit._time_counts({"case": row})


def test_effective_later_batch_is_not_the_first_nonempty_page_or_the_first_returned():
    h = _raw([_read()], [_time(_BAD), _read()], [_read(limit=2), _read(limit=32)], [_read(other=True)])[
        "messages"
    ]
    h[-1]["content"] = json.dumps(
        {"root_causes": [], "not_causes": [{"object": "frontend", "why": "未见日志"}]}
    )
    for _ in range(2):
        (action,), counts = _inspect(h)
        assert action["diagnostic_visible_from"] == 3 and action["issued"] == 2
        assert [(p["issued"], p["phase"], p["shown"]) for p in action["peers"]] == [
            (1, "earlier", 1),
            (3, "parallel", 1),
            (4, "later", 2),
            (5, "later", 32),
        ]
        assert [p["changed"] for p in action["peers"]] == [
            ["end_time"],
            ["end_time"],
            ["end_time", "limit"],
            ["end_time", "limit"],
        ]
        assert counts["first_rows_all_limited"] == counts["only_bad_fields_changed"] == 0
        assert counts["earlier_rows"] == counts["parallel_rows"] == counts["later_rows"] == 1
        assert counts["mention"] == 1 and counts["distinct_pages_after_diagnostic"] == 2
        h[5:7] = reversed(h[5:7])
        h[8:10] = reversed(h[8:10])


def test_one_reply_can_follow_two_issues_without_counting_two_pages():
    h = _raw([_time(_BAD), _time(_BAD)], [_read()])["messages"]
    actions, counts = _inspect(h)
    assert [a["issued"] for a in actions] == [1, 2]
    assert counts["rows_after_diagnostic"] == counts["only_bad_fields_changed"] == 2
    assert counts["first_rows_all_limited"] == 2
    assert counts["distinct_pages_after_diagnostic"] == counts["distinct_pages_with_rows"] == 1


def test_empty_page_is_not_promoted_and_later_bad_echo_does_not_count():
    args, text = empty(total=0, matched=0, **_PARAMS)
    h = _raw([_time(_BAD)], [result(params=args, body=text, status="no_data")], [_read()])["messages"]
    h[-2]["content"] = h[-2]["content"].replace(POD, "frontend-other", 1)
    (a,), counts = _inspect(h)
    assert [(p["issued"], p["state"]) for p in a["peers"]] == [(2, "empty")]
    assert counts["rows_after_diagnostic"] == counts["with_rows"] == 0


@pytest.mark.parametrize("fault", ["raw", "mismatch", "short"])
def test_an_unverified_error_receipt_does_not_authorize_a_reaction(fault):
    h = _raw([_time(_BAD)], [_read()])["messages"]
    msg = h[3]
    if fault == "raw":
        msg["content"] = "Unknown string format: null"
    elif fault == "mismatch":
        msg["content"] = msg["content"].replace(POD, "frontend-other", 1)
    else:
        msg["content"] = msg["content"][:-1]
    (a,), counts = _inspect(h)
    assert a["diagnostic_visible_from"] is None
    assert counts["rows_after_diagnostic"] == counts["only_bad_fields_changed"] == 0
    assert counts["later_rows"] == 1


def test_explicit_null_and_omitted_fields_do_not_count_as_identical_requests():
    h = _raw([_time(_BAD)], [_read()])["messages"]
    fn = h[2]["tool_calls"][0]["function"]
    sent = json.loads(fn["arguments"])
    del sent["exclude_filter"]
    fn["arguments"] = json.dumps(sent)
    h[-1]["content"] = "{"
    (a,), counts = _inspect(h)
    assert a["report"] is None and counts["readable"] == 0
    assert a["peers"][0]["changed"] == ["end_time", "exclude_filter"]
    assert counts["with_diagnostic"] == counts["later_rows"] == 1 and not counts["only_bad_fields_changed"]
