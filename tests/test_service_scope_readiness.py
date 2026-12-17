"""Readiness conflicts require direct evidence and complete service scope."""

from copy import deepcopy

import pytest
from test_endpoint_overlap_review import _exchange
from test_service_decision import _NAME, _batch, _page, _pair

from triage import service_decision, service_targets

_LABEL = '.metadata.labels["kubernetes.io/service-name"]=="frontend"'
_OTHER = '.metadata.labels["kubernetes.io/service-name"]=="frontend-external"'
_NAME_ONLY = '.metadata.name=="frontend-one"'
_ORDERS = ("before", "after", "parallel", "reversed")


def _page_with(value, *, whole, wrapped=False, single=False, selector=True, predicate=None, total=1):
    params, data = _page("slice")
    expr = params["jq_expr"].replace("{svc:", "{id:.metadata.name,svc:")
    row = data["results"][0]
    row["id"] = "frontend-one"
    if whole:
        expr = expr.replace("ready:.conditions.ready", "ready:.conditions")
    row["members"][0]["ready"] = value
    if single:
        data["scope"]["field_selector"] = params["field_selector"] = "metadata.name=frontend-one"
    if not selector:
        data["scope"]["label_selector"] = params["label_selector"] = None
    if predicate:
        expr = expr.replace(".items[] |", f".items[] | select({predicate}) |")
    if wrapped:
        expr = "[" + expr + "]"
        data["results"] = [data["results"]]
    params["jq_expr"] = expr
    data["total_items_processed"] = total
    return params, data


def _review(page, order):
    other = _exchange(*page, "test")[:2]
    good = _pair("slice")
    if order == "parallel":
        prior = _batch(other, good)
    elif order == "reversed":
        prior = _batch(good, other)
    elif order == "before":
        prior = list(other) + list(good)
    else:
        prior = list(good) + list(other)
    messages = list(_pair("service")) + prior
    before = deepcopy(messages)
    review = service_decision.preview(messages, _NAME, budget=2).summary
    assert messages == before
    return review


_FLAGS = [
    (False, False, True),
    (True, {"ready": False}, True),
    (True, False, False),
    (True, {}, False),
    (True, {"ready": None}, False),
    (True, {"ready": "false"}, False),
]


@pytest.mark.parametrize("whole,value,explicit", _FLAGS)
@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize("single", [False, True])
@pytest.mark.parametrize("order", _ORDERS)
def test_explicit_false_requires_the_selected_field_and_complete_scope(
    whole, value, explicit, wrapped, single, order
):
    view = _review(_page_with(value, whole=whole, wrapped=wrapped, single=single), order)
    conflict = explicit and not single
    assert view["need"] == ("conflict" if conflict else "matched")
    assert view["target_ready"] == (None if conflict else 1)
    assert (view["slice_basis"] is None) == conflict


@pytest.mark.parametrize("order", _ORDERS)
@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize(
    "expression,full",
    [
        (_LABEL, True),
        (_LABEL + " or " + _NAME_ONLY, True),
        (_NAME_ONLY + " or " + _LABEL, True),
        (_OTHER + " or " + _NAME_ONLY, False),
        (_NAME_ONLY, False),
    ],
)
@pytest.mark.parametrize("single", [True, False])
def test_a_name_disjunction_only_limits_the_target_if_no_service_branch_matches(
    expression, full, order, wrapped, single
):
    check = _page_with(False, whole=False, predicate=expression, single=single, selector=False, wrapped=wrapped)
    view = _review(check, order)
    assert view["need"] == ("conflict" if full and not single else "matched")


@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize("operator", ["=", " == "])
@pytest.mark.parametrize("condition", [_LABEL, _NAME_ONLY + " or " + _LABEL, _LABEL + " or " + _OTHER])
@pytest.mark.parametrize("explicit", [False, True])
def test_redundant_filter_cannot_hide_a_missing_row(wrapped, operator, condition, explicit):
    params, data = _page_with(
        False, whole=False, wrapped=wrapped, predicate=condition, selector=explicit, total=2
    )
    if explicit:
        data["scope"]["label_selector"] = params["label_selector"] = (
            "kubernetes.io/service-name" + operator + "frontend"
        )
    state = service_targets.assess(params, data, [], 2)["state"]
    assert state == ("ambiguous" if explicit else "checked")
    result = _review((params, data), "after")
    assert result["need"] == ("matched" if explicit else "conflict")
    assert len(result["evidence"]["slice"]) == (1 if explicit else 2)


@pytest.mark.parametrize("value", [True, None, 0, "false"])
def test_a_single_unknown_or_true_value_forbids_an_all_false_conclusion(value):
    params, data = _page_with({"ready": False}, whole=True)
    members = data["results"][0]["members"]
    members.append({"addresses": ["192.0.2.9"], "ready": {"ready": value}})
    assert _review((params, data), "after")["need"] == "matched"
