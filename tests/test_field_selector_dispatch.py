"""A wrapped array is local to a page. A later read cannot fill a gap in an earlier one."""

import json
from copy import deepcopy
from itertools import product

import pytest
from test_endpoint_query import query
from test_tool_localization_query import _raw

from scripts import field_selector_dispatch as trial
from triage import field_evidence, field_recheck

_A = {"peers": ["192.0.2.1"]}
_B = {"peers": ["192.0.2.2"]}
_EMPTY = {"peers": []}


def _input(rows, total=2, *, key=False, mode="two", wrapped=True, selector=True, **changes):
    params = trial._fixed("paymentservice", mode, "equality", wrapped, "retry", True)
    expr = params["jq_expr"]
    if key:
        expr = expr.replace("{peers:", "{slice:.metadata.name, peers:")
    call = query(expr, deepcopy(rows))
    result = call["result"]
    body = json.loads(result["data"])
    if selector:
        result["params"]["label_selector"] = body["scope"]["label_selector"] = params["label_selector"]
    body.update(total_items_processed=total, **changes)
    result["data"] = json.dumps(body)
    return call


def _read(call):
    messages = _raw([call])["messages"]
    before = deepcopy(messages)
    out = field_evidence.addresses(messages[-3]["tool_calls"][0], messages[-2])
    assert messages == before
    return out


@pytest.mark.parametrize(
    "pages,count,filled",
    [
        ([[_A], [_B]], 2, 2),
        ([[_A, _B]], 2, 2),
        ([[_B], [_A]], 2, 2),
        ([[_EMPTY], [_B]], 2, 1),
        ([[_B], [_EMPTY]], 2, 1),
        ([[_EMPTY], [_EMPTY]], 2, 0),
        ([[_A, _B], [_EMPTY]], 3, 2),
        ([[_A], [_EMPTY], [_B]], 3, 2),
    ],
)
def test_count_slice_rows_and_validate_each_member(pages, count, filled):
    state = "complete" if count == filled else "partial" if filled else "missing"
    assert _read(_input(pages, count)) == {
        "scope": "slices",
        "state": state,
        "rows": count,
        "populated": filled,
    }


@pytest.mark.parametrize(
    "change",
    [
        {"total": 1},
        {"total": 3},
        {"total": True},
        {"matches_found": 1},
        {"matches_found": False},
        {"notes": ["partial"]},
        {"stderr": "query failed"},
        {"mode": "conflict"},
        {"wrapped": False},
    ],
)
def test_scope_match_count_and_transport_are_checked_before_fields(change):
    assert _read(_input([[_A], [_B]], **change)) == {"state": "unverified"}


@pytest.mark.parametrize(
    "page",
    [
        None,
        False,
        {},
        _B,
        [],
        [None],
        [[[_B]]],
        [{}],
        [{"peers": "192.0.2.2"}],
        [{"peers": ["not-an-ip"]}],
        [{"peers": [], "extra": None}],
        [_B, _A],
    ],
)
@pytest.mark.parametrize("reverse", [True, False])
def test_a_valid_page_cannot_rescue_a_damaged_sibling(page, reverse):
    pages = [[_A], page]
    assert _read(_input(pages[::-1] if reverse else pages)) == {"state": "unverified"}


def test_only_valid_predicate_can_explain_a_filtered_page():
    assert _read(_input([[], [_B]], selector=False))["rows"] == 1
    assert _read(_input([[], []], mode="conflict"))["state"] == "absent"
    assert _read(_input([[], []])) == {"state": "unverified"}


@pytest.mark.parametrize("same", [True, False])
def test_identity_is_unique_across_the_entire_reply(same):
    pages = [[{**_A, "slice": "one"}], [{**_B, "slice": "one" if same else "two"}]]
    assert _read(_input(pages, key=True))["state"] == ("unverified" if same else "complete")


@pytest.mark.parametrize("order", [False, True])
def test_recheck_uses_its_own_pages(order):
    calls = [_input([[_A], [_B]]), _input([[_A], []])]
    if order:
        calls.reverse()
    messages = _raw([calls[0]], [calls[1]])["messages"]
    (latest,) = field_recheck.review(messages, source=1, kind="address_field")["last"]
    assert latest["evidence"] == _read(calls[1]) != _read(calls[0])


@pytest.mark.parametrize("spec", list(product(trial._SERVICES, trial._MODES, trial._KINDS, [True, False])))
def test_fixed_requests_and_roles_do_not_depend_on_later_pages(spec):
    original = trial._inputs(spec, False)
    correct = trial._inputs(spec, True)
    assert original[0] == correct[0]

    def params(batch):
        return json.loads(batch["tool_calls"][0]["function"]["arguments"])

    first, second = params(original[1]), params(correct[1])
    assert first["label_selector"] == "kubernetes.io/service-name=" + spec[0]
    assert first["jq_expr"].count(".ip]") == 1
    assert second == {**first, "jq_expr": first["jq_expr"].replace(".ip]", "]")}


@pytest.mark.parametrize(
    "bad",
    [
        {"notes": ["partial"]},
        {"stderr": "other"},
        {"matches_found": True},
        {"total_items_processed": True},
        {"results": [[_B], [_A]]},
        {"matches_found": 1},
        {"total_items_processed": 1},
        {"results": [_A, _B]},
    ],
)
def test_sdk_verification_rejects_ambiguous_totals_and_substitution(bad):
    data = {
        "notes": [],
        "stderr": None,
        "matches_found": 2,
        "total_items_processed": 2,
        "results": [[_A], [_B]],
    }
    assert trial._verify(data, 2, "two", True, "retry") == "addresses"
    with pytest.raises(ValueError):
        trial._verify({**data, **bad}, 2, "two", True, "retry")
