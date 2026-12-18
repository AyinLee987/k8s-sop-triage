"""Verify receipt timing and page selection against independent prefix reconstruction."""

from copy import deepcopy

import pytest
from test_endpoint_port_fields import need, page
from test_endpoint_query import ADDRESS, BAD_IP, IP, ITERATE, OK, query
from test_tool_followup_log import example
from test_tool_localization_query import _raw

from scripts import decision_drift as cli
from triage import decision_drift


def _verified(messages):
    original = deepcopy(messages)
    result = decision_drift.locate(messages, compacted=False)
    assert result
    cli._check_steps(messages, result)
    assert messages == original
    return result


@pytest.mark.parametrize(
    "damage",
    [
        "premature",
        "omitted",
        "wrong_page",
        "first_error",
        "count_type",
        "wrong_origin",
        "wrong_error_time",
        "missing_error",
        "extra_error",
        "wrong_turn",
        "extra_key",
        "wrong_count",
        "wrong_total",
    ],
)
def test_verification_rejects_unsupported_or_missing_receipt_claims(damage):
    messages = example()["messages"]
    result = _verified(messages)
    error = result["errors"][0]
    proof = error["followup"]
    if damage == "premature":
        proof["visible_from"] -= 1
    elif damage == "omitted":
        del error["followup"]
    elif damage == "wrong_page":
        proof["issued"] = [1]
    elif damage == "first_error":
        result["first_error"] = []
    elif damage == "count_type":
        proof["pages"][0]["shown"] = True
    elif damage == "wrong_origin":
        error["issued"] = 2
    elif damage == "wrong_error_time":
        error["visible_from"] -= 1
    elif damage == "missing_error":
        result["errors"] = []
    elif damage == "extra_error":
        result["errors"].append(error)
    elif damage == "wrong_turn":
        error["turn"] = 2
    elif damage == "extra_key":
        proof["pages"][0]["extra"] = None
    elif damage == "wrong_count":
        result["calls"] += 1
    elif damage == "wrong_total":
        result["turns"] -= 1
    with pytest.raises(ValueError):
        cli._check_steps(messages, result)


def test_receipt_order_is_distinct_from_issue_order_and_all_ties_are_required():
    error = query(IP, err=BAD_IP)
    good = query(ADDRESS, OK)
    rows = _raw([error, error, good], [good, good], [good])["messages"]
    result = _verified(rows)
    assert [e["issued"] for e in result["first_error"]] == [1, 2]
    proof = result["errors"][0]["followup"]
    assert proof["issued"] == [4, 5]
    proof["issued"].pop()
    proof["pages"].pop()
    with pytest.raises(ValueError):
        cli._check_steps(rows, result)


def test_earlier_partial_can_be_replaced_and_different_fields_do_not_tie():
    rows = _raw(
        [query(need("{port,protocol}"), err=ITERATE)],
        [page(".port", [8080]), page("{protocol}", [{"protocol": "TCP"}])],
        [page("{protocol,port}", [{"protocol": "TCP", "port": 8080}])],
    )["messages"]
    first = _verified(rows[:-2])["errors"][0]["followup"]
    assert first["issued"] == [2] and first["missing"] == ["protocol"]
    result = _verified(rows)
    assert result["errors"][0]["followup"]["issued"] == [4]
    result["errors"][0]["followup"] = first
    with pytest.raises(ValueError):
        cli._check_steps(rows, result)


def test_same_batch_replies_and_in_flight_requests_are_not_subsequent_observations():
    rows = example(same_turn=True)["messages"]
    result = _verified(rows)
    assert "followup" not in result["errors"][0]
    result["errors"][0]["followup"] = None
    with pytest.raises(ValueError):
        cli._check_steps(rows, result)
    req, failure, retry, reply, final = example()["messages"]
    assert decision_drift.locate([req, retry, failure, reply, final], compacted=False) is None
    assert "followup" not in _verified([req, failure, retry])["errors"][0]


def test_reversed_log_tie_requires_both_page_counts_in_order():
    req, failure, a, first, b, second, final = example({}, {})["messages"]
    a["tool_calls"].extend(b["tool_calls"])
    rows = [req, failure, a, second, first, final]
    result = _verified(rows)
    proof = result["errors"][0]["followup"]
    assert proof["issued"] == [2, 3]
    proof["pages"].reverse()
    with pytest.raises(ValueError):
        cli._check_steps(rows, result)
