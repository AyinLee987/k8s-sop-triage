"""Measure lookup opportunities without exposing identifiers or imputing a motive."""

import json
from copy import deepcopy

import pytest
from test_cart_reply_guards import _page
from test_cart_request_review import messages
from test_visible_failures import CODE, REQ, pair

from scripts import drift_request_links as links

_ID = "a99a0411-1234-4123-8877-fab123456789"


def _history(*origins, pattern=_ID, key="filter"):
    inputs = messages(*[_page(row) for row in origins], _page(pair(_ID)[1]))
    fn = inputs[-2]["tool_calls"][0]["function"]
    old = fn["arguments"]
    params = {**json.loads(old), key: pattern}
    fn["arguments"] = json.dumps(params)
    # Keep the real reply unavailable for the source check.
    inputs[-1]["content"] = "[withheld]"
    return [*inputs, {"role": "assistant", "content": "done"}]


def _audit(rows):
    before = deepcopy(rows)
    counts, found = links.audit(rows)
    assert before == rows
    text = json.dumps(found)
    assert _ID[:8] not in text and REQ not in text and "private" not in text
    return counts, found


@pytest.mark.parametrize("length", [7, 8, 12, 36])
def test_only_literal_full_or_eight_character_queries_bind_to_an_earlier_row(length):
    h = _history(pair(_ID)[1], pattern=_ID[:length])
    c, found = _audit(h)
    assert c["calls_with_source"] == 1 and c["calls"] == 2
    assert c["prefix"] == int(length >= 8) and c["full"] == int(length == 36)
    if length >= 8:
        (event,) = found
        assert ("source" in event) == (length in (8, 36))
        if "source" in event:
            assert event["source"] == {"issued": 1, "visible_from": 2, "line": 1}
        assert "reply" not in event
    else:
        assert not found


def test_an_id_on_the_same_batch_is_not_prior_evidence():
    rows = _history(pair(_ID)[1])
    rows[0]["tool_calls"] += rows.pop(2)["tool_calls"]
    rows[1], rows[2] = rows[2], rows[1]
    c, found = _audit(rows)
    assert not c["prefix"] and not c["calls_with_source"]
    assert c["shape"] == 1 and found[0]["issued"] == 2 and "source" not in found[0]


def test_ambiguous_prefix_repeated_page_and_conflicting_status_do_not_choose_a_witness():
    target = pair(_ID)[1]
    for other in [target, {**target, REQ: _ID[:8] + "-other"}]:
        c, found = _audit(_history(target, other, pattern=_ID[:8]))
        assert c["prefix"] == 1 and "source" not in found[0]
    c, found = _audit(_history(target, {**target, CODE: 200}))
    assert not c["full"] and not c["prefix"] and c["shape"] == 1


def test_filter_exclusions_and_uppercase_hits_are_screens_only():
    for key, pattern in [("exclude_filter", _ID), ("filter", _ID.upper())]:
        c, found = _audit(_history(pair(_ID)[1], pattern=pattern, key=key))
        assert c[key + "_full"] == 1 and "source" not in found[0]


def test_later_reply_counts_occurrences_in_the_request_field_not_incidental_strings():
    rows = messages(_page(pair(_ID)[1], {**pair("private-other")[1], "extra": _ID}))
    result = links._later(rows[0]["tool_calls"][0], rows[1], _ID)
    assert result == {"shown": 2, "same_request_lines": 1}
