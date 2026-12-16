"""Synthetic v2 coach timing. Issuance, visible offers and later reply evidence stay distinct."""

import json
from copy import deepcopy

import pytest
from test_coach_experiment import KEY, MODE, _empty_kind, tagged
from test_coach_experiment_v2 import V2, tagged_v2
from test_coach_followup import _events, _private
from test_query_arguments import _FILTER, _LABEL, broken
from test_query_arguments_history import _control, _messages
from test_query_comparison import COMPILE, SELECTOR
from test_table_columns import _REPAIRED, _service, _table

from triage import coach_experiment, coach_feedback, coach_followup, query_arguments


def _audit(raw):
    assert V2 == coach_feedback.ARGUMENT_MODE
    before = deepcopy(raw)
    result = coach_followup.audit(raw, mode=V2)
    assert raw == before
    assert coach_experiment.check(raw, V2) == (None, len(result["rows"]))
    assert result["hints"] == len(result["rows"])
    expected = {
        (source["call"], link["call"]): link["category"]
        for source in query_arguments.inspect(raw)["rows"]
        for link in source["later"]
    }
    observed = {
        (source["call"], link["call"]): link["query_result"]
        for source in result["rows"]
        for link in source["later"]
        if "query_result" in link
    }
    assert observed == expected
    public = json.dumps(result, ensure_ascii=False, allow_nan=False)
    _private(public)
    for marker in (_FILTER, _LABEL, ".metadata.name", "private-", "Double-quote", "jq_expr", "kubernetes_"):
        assert marker not in public
    return result


@pytest.mark.parametrize("kind", ["table", "jq"])
def test_only_same_target_and_filters_link_exact_or_changed_projection(kind):
    raw = tagged_v2(
        [kind],
        [_control(kind, expr=".spec.private-column"), _control(kind, namespace="private-other")],
        [_control(kind, rows=1), _control(kind, kind="services")],
    )
    (row,) = _audit(raw)["rows"]
    assert (row["code"], row["action"], row["next"]) == ("query_unquoted", "preview", "same_tool")
    assert row["earlier"] == [] and row["evidence_state"] == "checked"
    assert _events(row) == [(2, 2, 3, False, False, False), (4, 3, 4, False, False, True)]
    assert [m["evidence"] for m in row["later"]] == ["query_changed_projection", "query_exact"]
    assert [m["query_result"] for m in row["later"]] == ["empty", "nonempty"]


@pytest.mark.parametrize("kind", ["table", "jq"])
def test_delayed_hint_counts_parallel_and_already_sent_requests_and_retains_a_new_match(kind):
    raw = tagged_v2([kind, _control(kind)], [_control(kind)], [_control(kind)])
    messages = raw["messages"]
    messages[4], messages[5] = messages[5], messages[4]
    raw["tool_calls"].reverse()
    raw["conversation_history"] = raw.pop("messages")
    (row,) = _audit(raw)["rows"]
    assert (row["call"], row["turn"], row["visible_from"]) == (4, 1, 3)
    assert row["action"] == "verify" and row["earlier"] == [3, 2]
    assert _events(row) == [(1, 3, 4, False, False, True)]
    assert row["later"][0]["evidence"] == "query_exact"


def test_a_pending_match_is_an_earlier_request_even_if_its_reply_arrives_last():
    raw = tagged_v2([_control("jq")], ["jq"], [_control("jq")])
    messages = raw["messages"]
    messages.insert(-1, messages.pop(3))
    (row,) = _audit(raw)["rows"]
    assert (row["earlier"], row["action"], row["visible_from"]) == ([1], "verify", 3)
    assert _events(row) == [(3, 3, 4, False, False, True)]


def test_a_failed_prior_request_was_already_sent_even_without_an_evidence_link():
    raw = tagged_v2(["jq", _control("jq")], [_control("jq")])
    raw["tool_calls"][1]["result"]["status"] = "error"
    (offline,) = query_arguments.inspect(raw)["rows"]
    assert offline["earlier"] == []
    (row,) = _audit(raw)["rows"]
    assert row["action"] == "verify" and row["earlier"] == [2]
    assert _events(row) == [(3, 2, 3, False, False, True)]
    assert row["later"][0]["evidence"] == "query_exact"


@pytest.mark.parametrize("kind", ["table", "jq"])
def test_different_invalid_requests_are_not_identical_just_because_both_became_empty_objects(kind):
    raw = tagged_v2([kind], [kind], [kind], [_control(kind)])
    different = _messages(raw, 1)[0]["function"]
    different["arguments"] = broken(kind, value="private-filter" if kind == "table" else "app=private-other")
    assert all(call["result"]["params"] == {} for call in raw["tool_calls"][:3])
    result = _audit(raw)
    first, other, repeat = result["rows"]
    assert _events(first) == [(3, 3, 4, True, True, False), (4, 4, 5, False, False, True)]
    assert [m["evidence"] for m in first["later"]] == ["none", "query_exact"]
    assert other["later"] == [] and _events(repeat) == _events(first)[1:]
    assert result["later_calls"] == 2 and result["shared_calls"] == [4]


def test_parallel_hints_share_a_reply_without_swallowing_the_v1_column_repair():
    raw = tagged_v2(["table", _service(), "table"], [_control("table"), _table("services", _REPAIRED, count=1)])
    raw["tool_calls"].reverse()
    result = _audit(raw)
    first, column, last = result["rows"]
    assert [(r["call"], r["code"]) for r in result["rows"]] == [
        (3, "query_unquoted"),
        (4, "columns"),
        (5, "query_unquoted"),
    ]
    assert result["later_calls"] == 2 and result["shared_calls"] == [2]
    for row in (first, last):
        assert _events(row) == [(2, 2, 3, False, False, True)]
        assert row["later"][0]["evidence"] == "query_exact"
    assert _events(column) == [(1, 2, 3, False, False, True)]
    assert column["later"][0]["evidence"] == "columns_repaired"


@pytest.mark.parametrize(
    "kind,error,category",
    [("table", SELECTOR, "selector"), ("jq", COMPILE, "jq_syntax")],
    ids=["selector", "jq_syntax"],
)
def test_exact_comparison_can_itself_contain_a_diagnostic(kind, error, category):
    raw = tagged_v2([kind], [_control(kind, error=error)])
    (offline,) = query_arguments.inspect(raw)["rows"]
    assert offline["later"][0]["category"] == category
    (row,) = _audit(raw)["rows"]
    assert _events(row) == [(2, 2, 3, False, False, True)]
    assert row["later"][0]["evidence"] == "query_exact"
    assert row["later"][0]["query_result"] == category


@pytest.mark.parametrize("damage", ["failed_retry", "unreviewable_answer"])
def test_a_matched_request_alone_does_not_establish_comparable_reply_evidence(damage):
    raw = tagged_v2(["jq"], [_control("jq")])
    if damage == "failed_retry":
        raw["tool_calls"][1]["result"]["status"] = "error"
    else:
        raw["result"] = raw["messages"][-1]["content"] = "private-incomplete"
    (row,) = _audit(raw)["rows"]
    assert _events(row) == [(2, 2, 3, False, False, True)]
    assert row["later"][0]["evidence"] == "none"


def test_the_final_visible_decision_cannot_acquire_a_future_followup():
    raw = tagged_v2([_control("table"), "table"])
    (row,) = _audit(raw)["rows"]
    assert (row["action"], row["next"], row["earlier"], row["later"]) == ("verify", "final", [1], [])


def test_v1_default_stays_v1_even_when_the_two_versions_share_all_hint_text():
    old = tagged()
    new = old | {KEY: V2}
    baseline = coach_followup.audit(old)
    assert coach_followup.audit(old, mode=MODE) == baseline
    assert _audit(new)["rows"] == baseline["rows"]
    with pytest.raises(ValueError):
        coach_followup.audit(new)
    with pytest.raises(ValueError):
        coach_followup.audit(old, mode=V2)


@pytest.mark.parametrize("kind", ["table", "jq"])
def test_unexposed_v2_still_requires_the_correct_experiment_identity(kind):
    raw = _empty_kind(kind) | {KEY: V2}
    view = _audit(raw)
    assert view["rows"] == view["shared_calls"] == []
    assert view["hints"] == view["later_calls"] == 0
    with pytest.raises(ValueError):
        coach_followup.audit(raw)
    with pytest.raises(ValueError):
        coach_followup.audit(raw, mode="unknown")


def test_downgrading_a_query_hint_or_replacing_its_receipt_cannot_yield_a_followup():
    raw = tagged_v2(["table"], [_control("table")])
    with pytest.raises(ValueError):
        coach_followup.audit(raw | {KEY: MODE})
    raw["tool_calls"][0]["result"]["data"] = "private-bad-body"
    with pytest.raises(ValueError) as exc:
        coach_followup.audit(raw, mode=V2)
    assert "private-" not in str(exc.value)
