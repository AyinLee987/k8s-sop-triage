"""Local query previews. No historical records or untrusted filters."""

import json
import re
from copy import deepcopy

import pytest
from test_cart_focus_group import _REASON, requests
from test_cart_gap_coach import filtered, prefix
from test_cart_rpc_review import example
from test_visible_failures import REQ

from triage import cart_focus as focus


def test_match_two_independent_fields_with_fixed_case_under_holmes_flags():
    _, _, initial = requests()
    msgs = prefix(initial)
    before = deepcopy(msgs)
    plan = focus.group_preview(msgs, 1, limit=6, events_only=True)
    assert msgs == before and plan and "private" not in repr(plan)
    assert plan.completion_lines == (1, 2)
    broad = focus.group_preview(msgs, 1, limit=6)
    assert plan.params == {**broad.params, "filter": plan.params["filter"]}
    match = re.compile(plan.params["filter"], re.IGNORECASE).search
    for key in ("private-AA", "private-aa"):
        for event in ("request started", "request error", "request complete"):
            row = {REQ: key, "message": event}
            for obj in (row, dict(reversed(row.items()))):
                assert match(json.dumps(obj)) and match(json.dumps(obj, separators=(",", ":")))
    for key, event in (
        ("private-Aa", "request complete"),
        ("private-aa2", "request error"),
        ("private-AA", "REQUEST ERROR"),
        ("private-aa", "request complete."),
        ("private-aa", "business"),
    ):
        assert not match(json.dumps({REQ: key, "message": event}))
    assert not match(json.dumps({REQ: "private-aa", "MESSAGE": "request error"}))
    assert not match(json.dumps({REQ.upper(): "private-aa", "message": "request complete"}))


def test_both_lookup_modes_require_exactly_the_proposed_arguments():
    a, b, initial = requests()
    msgs = prefix(initial)
    for events in (False, True):
        plan = focus.group_preview(msgs, 1, limit=4, events_only=events)
        later = filtered(b[0], a[0], b[1], a[1], include=plan.params["filter"])
        extra = prefix(initial, later)[2:]
        assert not focus.link_group(msgs, 1, extra, limit=4, events_only=not events)
        result = focus.link_group(msgs, 1, extra, limit=4, events_only=events)
        assert result["unresolved"] == [] and len(result["recovered"]) == 2
        assert "private" not in json.dumps(result)


@pytest.mark.parametrize(
    "other",
    [
        {REQ: "private-AA", "message": "business"},
        {REQ: "private-AA", "message": "business", "nested": {"message": "request complete"}},
        {REQ: "different", "message": "request error", "nested": {REQ: "private-AA"}},
    ],
)
def test_nested_fields_cannot_certify_a_page(other):
    a, b, initial = requests()
    msgs = prefix(initial)
    plan = focus.group_preview(msgs, 1, limit=4, events_only=True)
    extra = prefix(initial, filtered(a[0], a[1], b[1], other, include=plan.params["filter"]))[2:]
    assert focus.link_group(msgs, 1, extra, limit=4, events_only=True) is None


def test_retain_known_start_contradiction_and_only_recover_the_other_request():
    a, b, initial = requests()
    msgs = prefix(initial)
    plan = focus.group_preview(msgs, 1, limit=5, events_only=True)
    late = {**a[1], "message": "request started"}
    later = filtered(late, a[0], b[0], a[1], b[1], include=plan.params["filter"])
    extra = prefix(initial, later)[2:]
    result = focus.link_group(msgs, 1, extra, limit=5, events_only=True)
    assert result["unresolved"] == [1] and [r["line"] for r in result["recovered"]] == [2]


def test_length_is_checked_after_adding_events_and_no_implicit_expansion():
    messages = prefix(filtered(*(example(_REASON, str(i) + "x" * 117)[1] for i in range(8))))
    assert focus.group_preview(messages, 1, limit=60)
    assert not focus.group_preview(messages, 1, limit=60, events_only=True)
    for value in (True, 1, None, "yes"):
        assert not focus.group_preview(prefix(requests()[2]), 1, events_only=value)
    for value in (1, None, "yes"):
        assert not focus.group_preview(prefix(requests()[2]), 1, limit=60, events_only=value)
