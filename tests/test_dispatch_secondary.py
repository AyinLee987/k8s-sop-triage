"""Withholding a second edit must never imply that the first edit is enough."""

import json
from copy import deepcopy

import pytest
from test_dispatch_recheck import _LABEL, _selected
from test_endpoint_dispatch import CORRECT, FIRST, SECOND, _bad
from test_endpoint_query import query
from test_table_columns import _REPAIRED, _service, _table
from test_table_dispatch import _prefix, _reduced

from triage import dispatch_review


def _check(prefix, position=1, *, quote=True):
    req = prefix[-1]["tool_calls"][position - 1]
    if quote:
        fn = req["function"]
        token = json.dumps(_LABEL)
        assert fn["arguments"].count(token) == 1
        fn["arguments"] = fn["arguments"].replace(token, _LABEL)
    before = deepcopy(prefix)
    result = dispatch_review.plan(prefix)
    assert prefix == before and result.state == "ready"
    (item,) = [n for n in result.items if n.summary["position"] == position]
    assert _LABEL not in repr(result)
    return item


def _verify(item, reason, prior):
    row = item.summary
    assert row["action"] == "verify" and item.params is None
    assert row["category"] == "arguments" and row["reason"] == "check_repaired" and row["prior"] == prior
    assert reason in row["advice"] and "预览" not in row["advice"]


def _table_fix():
    return _table("services", _REPAIRED, count=1, label=_LABEL)


@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize("kind", ["table", "endpoint"])
def test_a_parallel_fix_cannot_license_a_quote_only_edit_that_repeats_the_problem(kind, reverse):
    if kind == "endpoint":
        first = [_selected(_bad())]
        batch = [_selected(query(SECOND)), _selected(query(CORRECT))]
        note, controls = "地址字符串", []
    else:
        first = [_service(label=_LABEL)]
        batch = [_reduced(label=_LABEL), _table_fix()]
        note, controls = "列", [1]
    if reverse:
        batch.reverse()
    _verify(_check(_prefix(first, batch), 2 if reverse else 1), note, controls)


def test_a_projection_that_was_already_used_does_not_hide_a_newer_failure():
    earlier = [_table_fix()]
    error = [_service(label=_LABEL)]
    pending = [_reduced(label=_LABEL)]
    _verify(_check(_prefix(earlier, error, pending)), "列", [2])
    cleared = _check(_prefix(error, earlier, pending))
    assert cleared.summary["action"] == "preview" and cleared.summary["prior"] == []


@pytest.mark.parametrize("reverse", [False, True])
def test_ambiguous_previous_tables_do_not_pick_a_winner(reverse):
    previous = [_service(label=_LABEL), _table_fix()]
    if reverse:
        previous.reverse()
    item = _check(_prefix(previous, [_reduced(label=_LABEL)]))
    _verify(item, "多个候选", [])


def test_a_pending_unparseable_sibling_does_not_hide_a_known_loss():
    prefix = _prefix([_service(label=_LABEL)], [_reduced(label=_LABEL), _table_fix()])
    prefix[-1]["tool_calls"][1]["function"]["arguments"] = "?"
    _verify(_check(prefix), "列", [1])


def _good():
    return _selected(query(FIRST.replace("hosts", "addr").replace(".ip", ""), [{"addr": ["example"]}]))


@pytest.mark.parametrize("quote", [False, True])
def test_a_successful_control_is_never_described_as_an_error(quote):
    prefix = _prefix([_selected(_bad())], [_good()], [_selected(query(SECOND.replace("peers", "healthy")))])
    item = _check(prefix, quote=quote)
    row = item.summary
    assert row["action"] == "verify" and "地址字符串" in row["advice"]
    assert row["prior"] == [2] and "曾报错" not in row["advice"]


@pytest.mark.parametrize("prior", ["success", "mixed", "unknown", "none"])
def test_recognized_string_index_does_not_require_a_second_draft(prior):
    error = _selected(_bad())
    groups = {
        "success": [[error], [_good()]],
        "mixed": [[error, _good()]],
        "unknown": [[error], [_good()]],
        "none": [],
    }
    prefix = _prefix(*groups[prior], [_selected(query(SECOND))])
    if prior == "unknown":
        prefix[-2]["content"] = "unverified"
    _verify(_check(prefix), "地址字符串", [])


def test_both_recent_errors_can_be_referenced_when_they_agree():
    peers = [_selected(_bad()), _selected(_bad(FIRST.replace("hosts", "addr")))]
    _verify(_check(_prefix(peers, [_selected(query(SECOND))])), "地址字符串", [1, 2])
