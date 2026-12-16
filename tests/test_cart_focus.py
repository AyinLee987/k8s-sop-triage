"""Private query drafts must stay local and recover the exact selected completion."""

import json
import re
from copy import deepcopy

import pytest
from test_cart_gap_coach import filtered, prefix
from test_cart_rpc_rejection import _pair
from test_cart_rpc_review import example
from test_log_funnel import POD
from test_visible_failures import MS, REQ

from triage import cart_focus as focus


def fixture():
    a = example("failed to get shipping quote: rpc error: code = Unavailable desc = test", "private-Test_a")
    b = tuple({**r, REQ: "private-test_a"} for r in a)
    first = filtered(a[1], b[1])
    msgs = prefix(first)
    p = focus.preview(msgs, 1, 1)
    return first, msgs, p, a, b


def test_preview_is_private_case_sensitive_and_does_not_change_the_time_or_limit():
    first, msgs, p, a, b = fixture()
    assert p.params == {**first[0], "filter": p.params["filter"]}
    assert p.issued == p.completion_line == 1
    assert not any(x in repr(p) for x in ("private", POD, "http"))
    expr = re.compile(p.params["filter"], re.IGNORECASE)
    for row in a:
        assert expr.search(json.dumps(row))
        assert expr.search(json.dumps(row, separators=(",", ":")))
    for row in (*b, {REQ: "private-Test_abc"}, {"HTTP.REQ.ID": "private-Test_a"}):
        assert not expr.search(json.dumps(row))
    p.params["filter"] = "untrusted"
    assert focus.preview(msgs, 1, 1).params["filter"] == expr.pattern


@pytest.mark.parametrize(("issued", "line"), [(2, 1), (0, 1), (True, 1), (1, True), (1, 1.0), (1, -1), (1, 3)])
def test_only_visible_coordinates_are_selectable(issued, line):
    _first, msgs, _p, _a, _b = fixture()
    assert focus.preview(msgs, issued, line) is None


def test_no_preview_for_one_line_cap_or_pattern_characters_in_an_id():
    _, d = _pair()
    assert not focus.preview(prefix(filtered(d)), 1, 1)
    for key in ("x.*", "x|y", "x]", "x\\d", 'x"', "x" * 129):
        assert not focus.preview(prefix(filtered({**d, REQ: key}, d)), 1, 1)


def test_link_requires_a_same_page_pair_for_the_selected_exact_completion():
    first, msgs, p, a, _b = fixture()
    second = filtered(*a, include=p.params["filter"])
    extra = prefix(first, second)[2:]
    before = deepcopy((msgs, extra))
    found = focus.link(msgs, 1, 1, extra)
    assert found == {
        "original": {"issued": 1, "completion_line": 1},
        "later": {
            "issued": 2,
            "turn": 2,
            "visible_from": 3,
            "error_line": 1,
            "completion_line": 2,
            "rpc": "shippingservice.GetQuote",
            "code": "Unavailable",
        },
        "uses_id_filter": True,
    }
    assert focus.link(msgs, 1, 2, extra) is None
    assert (msgs, extra) == before
    assert "private" not in json.dumps(found)
    # Alternate controls may recover the exact same target too.
    other = prefix(first, filtered(*a, include="request error|request complete"))[2:]
    assert focus.link(msgs, 1, 1, other) == {**found, "uses_id_filter": False}


@pytest.mark.parametrize(
    "issue",
    ["case", "different", "changed", "no_error", "early", "not_visible", "reused", "invalid", "wrong_row"],
)
def test_neither_similar_lookups_nor_shifted_sources_can_establish_recovery(issue):
    first, msgs, p, a, b = fixture()
    rows = list(a)
    if issue == "case":
        rows = list(b)
    if issue == "different":
        rows = [{**row, REQ: "another"} for row in a]
    if issue == "changed":
        rows[1] = {**rows[1], MS: 13}
    if issue == "no_error":
        rows = [a[1], a[1]]
    if issue == "early":
        rows.reverse()
    if issue == "wrong_row":
        rows = [b[1], *rows]
    extra = prefix(first, filtered(*rows, include=p.params["filter"]))[2:]
    if issue == "not_visible":
        extra.pop()
    if issue == "reused":
        extra = msgs
    if issue == "invalid":
        extra[1]["status"] = "error"
    assert not focus.link(msgs, 1, 1, extra)


def test_matching_nested_identifier_cannot_license_an_unrelated_completion():
    first, msgs, p, a, b = fixture()
    injected = {**b[1], "more": {REQ: a[1][REQ]}}
    extra = prefix(first, filtered(injected, *a, include=p.params["filter"]))[2:]
    assert not focus.link(msgs, 1, 1, extra)


def test_changed_source_with_consistent_footer_is_not_a_match():
    first, msgs, p, a, _ = fixture()
    args, text = filtered(*a, include=p.params["filter"])
    args["pod_name"] = "frontend-second"
    extra = prefix(first, (args, text.replace(POD, args["pod_name"])))[2:]
    assert not focus.link(msgs, 1, 1, extra)
