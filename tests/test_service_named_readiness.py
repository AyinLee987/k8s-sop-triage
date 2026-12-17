"""A narrow negative may contradict a specific witness, but never the entire Service."""

import json

import pytest
from test_endpoint_overlap_review import _exchange
from test_service_decision import _NAME, _batch, _named_slice, _pair
from test_service_scope_readiness import _NAME_ONLY, _ORDERS, _page_with

from triage import service_assist, service_decision


def _observation(value, *, scope, whole, wrapped=False, extra=(), sibling=False):
    params, data = _page_with(
        {"ready": value} if whole else value,
        whole=whole,
        single=scope == "field",
        predicate=_NAME_ONLY if scope == "predicate" else None,
        selector=scope != "predicate",
    )
    members = data["results"][0]["members"]
    for i, other in enumerate(extra, 2):
        members.append({"addresses": [f"192.0.2.{i}"], "ready": {"ready": other} if whole else other})
    if sibling:
        assert scope == "wide"
        row = _page_with({"ready": True} if whole else True, whole=whole)[1]["results"][0]
        row["id"] = "frontend-two"
        data["results"].append(row)
        data.update(matches_found=2, total_items_processed=2)
    if wrapped:
        params["jq_expr"] = "[" + params["jq_expr"] + "]"
        data["results"] = [data["results"]]
        data["matches_found"] = 1
    return _exchange(params, data, "inspection")[:2]


def _history(page, order, name="frontend-one", mode="aligned"):
    good = _exchange(*_named_slice(name, mode, 1), "first")[:2]
    return (
        list(_pair("service"))
        + {
            "before": [*page, *good],
            "after": [*good, *page],
            "parallel": _batch(good, page),
            "reversed": _batch(page, good),
        }[order]
    )


@pytest.mark.parametrize("order", _ORDERS)
@pytest.mark.parametrize("scope", ("field", "predicate", "wide"))
@pytest.mark.parametrize("wrapped", (False, True))
@pytest.mark.parametrize("whole", (False, True))
@pytest.mark.parametrize("mode", ("aligned", "public_port"))
def test_same_name_cancels_old_match_or_difference(order, scope, wrapped, whole, mode):
    page = _observation(
        False, scope=scope, whole=whole, wrapped=wrapped, extra=(False,), sibling=scope == "wide"
    )
    messages = _history(page, order, mode=mode)
    state = service_decision.preview(messages, _NAME, budget=1).summary
    assert state["need"] == "conflict"
    assert state["target_ready"] is state["slice_basis"] is None
    assert not state["selected"] and len(state["evidence"]["slice"]) == 2
    assert "frontend-one" not in json.dumps(state)
    assert service_decision.link(messages, _NAME, [], budget=1) == state


@pytest.mark.parametrize("order", _ORDERS)
@pytest.mark.parametrize("scope", ("field", "predicate"))
@pytest.mark.parametrize(
    "name,value,extra",
    [
        ("frontend-other", False, ()),
        ("frontend-one", False, (None,)),
        ("frontend-one", False, (True,)),
        ("frontend-one", None, ()),
        ("frontend-one", 0, ()),
        ("frontend-one", "false", ()),
    ],
)
def test_never_generalize_by_address_or_missing_flag(order, scope, name, value, extra):
    page = _observation(value, scope=scope, whole=True, extra=extra)
    state = service_decision.preview(_history(page, order, name), _NAME, budget=2).summary
    assert state["need"] == "matched" and state["target_ready"] == 1


def test_narrow_page_alone_needs_full_service_read_and_respects_boundary():
    page = _observation(False, scope="field", whole=False)
    isolated = service_decision.preview([*_pair("service"), *page], _NAME, budget=2)
    assert isolated.summary["need"] == "slice" and isolated.summary["selected"] == ["slice"]
    messages = _history(page, "after")
    plan = service_decision.preview(messages, _NAME, budget=2, since_turn=3)
    assert plan.summary["need"] == "both" and plan.summary["slice_basis"] is None
    result = service_assist.run(messages, _NAME, budget=2, dispatch_batch=lambda _: pytest.fail("dispatch"))
    assert result.state == "idle" and result.summary["need"] == "conflict"
