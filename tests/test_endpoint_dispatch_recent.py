"""A newer uncertain peer can veto a comparison, never confirm an older target."""

import json

import pytest
from test_decision_ports import _selector
from test_endpoint_dispatch import (
    CORRECT,
    FIRST,
    MEMBERS,
    _bad,
    _choices,
    _filtered,
    _prefix,
)
from test_endpoint_query import query
from test_endpoint_retry import BOTH
from test_table_dispatch import _prefix as pending

from triage import decision_drift

_ADDRESS = FIRST.replace(".ip", "")
_OLD = _bad(MEMBERS)
_NEXT = query(CORRECT)


def _peer(kind):
    if kind == "unknown":
        return query(".items[]|{x:.unknown}")
    if kind == "empty_selector":
        return _selector(query(_ADDRESS), "label_selector", "", None)
    if kind == "inconsistent":
        return query(
            ".items[] | {n:(.endpoints|length),a:[.endpoints[].addresses[]]}", [{"n": 0, "a": ["example"]}]
        )
    return query(_ADDRESS, version="v1")


def _plan(*batches):
    (item,) = _choices(*_prefix(*batches, [_NEXT]))
    assert item.expression is None
    return item


@pytest.mark.parametrize("issue", ["wrong_version", "unknown", "empty_selector", "inconsistent"])
@pytest.mark.parametrize("timing", ["later", "tied", "tied_reverse"])
def test_unverified_comparable_receipt_cannot_be_skipped_to_find_a_field_loss(issue, timing):
    peer = _peer(issue)
    batches = (
        ([_OLD], [peer])
        if timing == "later"
        else ([peer, _OLD] if timing == "tied_reverse" else [_OLD, peer],)
    )
    old = _plan(*batches)
    assert (old.status, old.reason) == ("hold", "unverified_history")
    step = decision_drift.pending(pending(*batches, [_NEXT]), compacted=False)
    assert step and not step["gaps"]


@pytest.mark.parametrize("issue", ["wrong_version", "unknown", "empty_selector", "inconsistent"])
def test_a_newer_clear_control_allows_a_fresh_gap_despite_an_older_unknown(issue):
    item = _plan([_peer(issue)], [_OLD])
    assert item.reason == "field_omitted" and item.controls == (2,)


@pytest.mark.parametrize(
    "peer",
    [
        query(_filtered(_ADDRESS, "another"), version="v1"),
        _selector(
            query(_ADDRESS, version="v1"), "field_selector", "metadata.name=other", "metadata.name=other"
        ),
        _selector(query(_ADDRESS, version="v1"), "namespace", "other", "other"),
    ],
)
def test_explicitly_different_scope_does_not_block_a_valid_comparison(peer):
    item = _plan([_OLD], [peer])
    assert item.reason == "field_omitted" and item.controls == (1,)


def test_no_detailed_gap_when_intervening_reply_echo_is_broken():
    h = pending([_bad(BOTH)], [query(_ADDRESS)], [_NEXT])
    assert not decision_drift.pending(h, compacted=False)["gaps"]
    h[-2]["content"] = h[-2]["content"].replace("hosts", "changed", 1)
    step = decision_drift.pending(h, compacted=False)
    assert step and not step["gaps"] and "endpoint_changes" not in step


def test_optional_selector_default_still_requires_original_argument_echo():
    h, indices = _prefix([_OLD], [query(_ADDRESS)], [_NEXT])
    fn = h[-3]["tool_calls"][0]["function"]
    params = json.loads(fn["arguments"])
    params.pop("label_selector")
    fn["arguments"] = json.dumps(params)
    (item,) = _choices(h, indices)
    assert item.status == "hold" and item.reason == "unverified_history"


@pytest.mark.parametrize("field", ["label_selector", "field_selector"])
def test_omitted_selector_with_exact_argument_echo_and_null_scope_can_support_a_gap(field):
    prior = _bad(MEMBERS)
    assert prior["result"]["params"].pop(field) is None
    item = _plan([prior])
    assert item.reason == "field_omitted" and item.controls == (1,)


def test_a_verified_non_port_page_is_not_a_stale_gap():
    item = _plan([_OLD], [query(_ADDRESS, [{"hosts": ["example"]}])])
    assert item.status == "hold" and item.reason == "no_access_risk" and item.controls == (2,)
