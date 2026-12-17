"""Only omitted optional null selectors can reserve a fixed historical read."""

import json
from copy import deepcopy

import pytest
from test_endpoint_overlap_review import _exchange
from test_service_assist import _send, _stop
from test_service_decision import _NAME, _SIDES, _batch, _page, _pair

from scripts import service_pair_controls as fixture
from triage import service_assist as assist
from triage import service_decision as decision


def _compact(side, mode="aligned", service=_NAME):
    params, data = _page(side, mode, service=service)
    params = {k: v for k, v in params.items() if v is not None}
    return _exchange(params, data, "prior-" + side)[:2]


@pytest.mark.parametrize("name,mode,need,count", tuple(fixture._matrix()))
@pytest.mark.parametrize("side", _SIDES)
def test_one_remaining_request_fills_the_other_side(name, mode, need, count, side):
    missing = next(s for s in _SIDES if s != side)
    history = _batch(_compact(side, mode, name))
    before = deepcopy(history)
    expected = decision.preview(_batch(_pair(side, mode, service=name)), name, budget=1)
    plan = decision.preview(history, name, budget=1)
    assert plan == expected and plan.summary["selected"] == [missing]
    assert plan.summary["already_issued"] == [side] and history == before
    result = assist.run(
        history, name, budget=1, dispatch_batch=lambda q: _send(history, q, mode=mode, service=name)
    )
    assert result.state == "checked" and result.offered == 1
    assert (result.summary["need"], result.summary["target_ready"]) == (need, count)
    assert result.summary["evidence"] == {
        side: [{"issued": 1, "turn": 1, "visible_from": 2}],
        missing: [{"issued": 2, "turn": 2, "visible_from": 3}],
    }
    assert history[:2] == before
    assert assist.run(history, name, budget=2, dispatch_batch=_stop).state == "idle"


@pytest.mark.parametrize("side", _SIDES)
@pytest.mark.parametrize("window", [None, 2])
def test_pending_and_late_reply_reserve_the_read_but_do_not_cross_a_change_boundary(side, window):
    other = next(s for s in _SIDES if s != side)
    first, late = _compact(side)
    plan = decision.preview([first], _NAME, budget=2, since_turn=window)
    assert plan.summary["selected"] == [other] and plan.summary["pending"] == [side]
    outcome = decision.link([first], _NAME, [*_pair(other), late], budget=1, since_turn=window)
    assert outcome["pending"] == [] and outcome["already_issued"] == [side]
    if window:
        assert outcome["window"]["blocked_by_prior"] == [side]
        assert not outcome["evidence"][side] and outcome["need"] == side
    else:
        assert outcome["need"] == "matched" and outcome["evidence"][side][0]["visible_from"] == 3


@pytest.mark.parametrize("side", _SIDES)
@pytest.mark.parametrize("bad", ["status", "api_version", "namespace", "echo", "role", "hidden", "selector"])
def test_a_reservation_is_not_evidence_of_a_valid_response(side, bad):
    params, data = _page(side)
    omitted = next(k for k, v in params.items() if v is None)
    del params[omitted]
    if bad in ("api_version", "namespace"):
        data["scope"][bad] = "wrong"
    elif bad == "selector":
        data["scope"][omitted] = "wrong"
    request, reply, _ = _exchange(params, data, "prior")
    if bad == "echo":
        reply["content"] = reply["content"].replace("boutique", "private", 1)
    elif bad == "status":
        reply["status"] = "error"
    elif bad == "role":
        reply["function"] = {}
    elif bad == "hidden":
        reply["images"] = ["private"]
    plan = decision.preview([request, reply], _NAME, budget=2)
    assert plan.summary["already_issued"] == [side] and plan.summary["unverified"] == [side]
    assert plan.summary["evidence"][side] == [] and side not in plan.summary["selected"]


@pytest.mark.parametrize("side", _SIDES)
@pytest.mark.parametrize(
    "change", ["namespace", "kind", "remove_required", "literal_null", "extra", "projection", "tool"]
)
def test_reservation_must_match_the_fixed_request_apart_from_optional_nulls(side, change):
    req, _ = _compact(side)
    fn = req["tool_calls"][0]["function"]
    args = json.loads(fn["arguments"])
    if change in ("namespace", "kind"):
        del args[change]
    elif change == "remove_required":
        del args["field_selector" if side == "service" else "label_selector"]
    elif change == "literal_null":
        args["label_selector" if side == "service" else "field_selector"] = "null"
    elif change == "extra":
        args["other"] = None
    elif change == "projection":
        args["jq_expr"] = ".items[]"
    else:
        fn["name"] = "other"
    fn["arguments"] = json.dumps(args)
    assert decision.preview([req], _NAME, budget=2).summary["already_issued"] == []


def test_an_appended_batch_must_still_match_the_actual_frozen_plan_exactly():
    assert decision.link([], _NAME, list(_compact("service")), budget=1) is None
    assert decision.link([], _NAME, _batch(_pair("service"), _compact("slice")), budget=2) is None


@pytest.mark.parametrize("side", _SIDES)
@pytest.mark.parametrize("partial", [True, False])
@pytest.mark.parametrize(
    "change", ["none", "foreign", "extra", "broad", "version", "scope", "no_echo", "arbitrary", "conflict"]
)
def test_alternative_projection_uses_only_its_actual_fields_and_scope(side, partial, change):
    from scripts import service_partial_dispatch as controls

    args, data = _page(side)
    args["jq_expr"] = controls._FIELDS[side + ("_partial" if partial else "_full")][1]
    omitted = next(k for k, v in args.items() if v is None)
    del args[omitted]
    active = "field_selector" if side == "service" else "label_selector"
    if partial:
        for row in data["results"]:
            del row["ports"]
    if change == "foreign":
        args[active] = data["scope"][active] = args[active].replace(_NAME, "cartservice")
    elif change == "extra":
        args["unknown"] = None
    elif change == "broad":
        args.pop(active)
        data["scope"][active] = None
    elif change == "version":
        data["scope"]["api_version"] = "v0"
    elif change == "scope":
        data["scope"][omitted] = "other"
    elif change == "arbitrary":
        args["jq_expr"] = "."
    elif change == "conflict":
        data["notes"] = ["warning"]
    req, reply, _ = _exchange(args, data, "prior")
    if change == "no_echo":
        reply["content"] = reply["content"].replace("boutique", "other", 1)
    before = deepcopy([req, reply])
    plan = decision.preview([req, reply], _NAME, budget=2)
    assert before == [req, reply] and plan.summary["already_issued"] == []
    # A verified broad page identifies the target from its rows, never from a filled-in selector.
    supported = change in ("none", "broad")
    assert bool(plan.summary["evidence"][side]) == supported
    assert (side in plan.summary["selected"]) == (partial or not supported)
    assert not plan.summary["pending"] and not plan.summary["unverified"]
