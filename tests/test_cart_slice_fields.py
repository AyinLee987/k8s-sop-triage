"""Caller-only port projection. No external log, model, interpreter or trace."""

import json
from copy import deepcopy

import pytest
from test_cart_reply_guards import _page
from test_cart_request_review import messages
from test_cart_rpc_rejection import CART, CONVERT, QUOTE
from test_cart_rpc_review import example
from test_cart_slice_draft import _assistant, _model, _request
from test_endpoint_overlap_review import _exchange
from test_service_decision import _batch, _pair

from scripts import cart_slice_dispatch as fixture
from triage import (
    cart_slice_draft,
    cart_slice_fields,
    dispatch_response,
    endpoint_evidence,
    service_decision,
    service_requirements,
    service_targets,
)

_PATHS = [(CART, "cartservice"), (QUOTE, "shippingservice"), (CONVERT, "currencyservice")]


def _packet(reason, name, mode, wrapped):
    history = messages(_page(*example(reason, "private")))
    query = fixture._broad(wrapped, False)
    pending = _assistant(_request(query["jq_expr"]))
    unchanged = deepcopy(history), deepcopy(pending)
    model = _model(pending)
    prepared = dispatch_response.prepare_cart(history, model, target_only=True)
    assert prepared.state == "ready" and prepared.positions == (1,)
    revised = json.loads(prepared.message.tool_calls[0].function.arguments)
    assert (
        prepared.message.tool_calls[0].function.arguments
        == cart_slice_draft.prepare([*history, pending], target_only=True).message["tool_calls"][0]["function"][
            "arguments"
        ]
    )
    assert unchanged == (history, pending)
    assert revised["jq_expr"].replace(cart_slice_fields.suffix(name), "") == query["jq_expr"]
    assert cart_slice_fields.split(revised["jq_expr"]) == (fixture._broad(wrapped, True)["jq_expr"], name)
    _, objects = fixture._world(name, mode, 3)
    rows = fixture._expected(objects, wrapped, False)
    items = rows[0] if wrapped else rows
    items[1]["slicePorts"] = objects[1]["ports"]
    data = {
        "results": rows,
        "matches_found": len(rows),
        "total_items_processed": 3,
        "notes": [],
        "stderr": None,
        "scope": {
            "resource": "endpointslices",
            "namespace": "boutique",
            "api_version": "discovery.k8s.io/v1",
            "field_selector": None,
            "label_selector": None,
        },
    }
    return revised, data, items


def _decision(params, data, name, mode="aligned"):
    batch = _batch(_pair("service", mode, service=name), _exchange(params, data, "selective")[:2])
    return service_decision.preview(batch, name, budget=2).summary


@pytest.mark.parametrize("reason,name", _PATHS)
@pytest.mark.parametrize("wrapped", (True, False))
@pytest.mark.parametrize("mode", fixture.caller._MODES)
def test_peers_have_members_but_no_port_observations(reason, name, wrapped, mode):
    params, data, rows = _packet(reason, name, mode, wrapped)
    before = deepcopy(data)
    view = service_requirements._page({"turn": 1, "visible_from": 2, "call": 2}, (params, data), [])
    assert view["state"] == "checked" and view["port_service"] == name
    cohort = service_requirements.cohort({"first": {"state": "ready", "pages": [view]}})
    assert cohort["slice_projection"] == {"requested": 1, ("nested_only" if wrapped else "absent"): 2}
    service_mode = "selector" if mode == "selector" else "aligned"
    svc = _pair("service", service=name)
    if mode == "service_target":
        fixed = fixture.window.controls._fixed(name, "services")
        pages = fixture.window._snapshot(name, mode)["services"]
        from test_service_targets_controls import _synthetic

        _, _, saved = _synthetic(name, "services", pages)
        svc = _exchange(fixed, json.loads(saved["result"]["data"]), "service")[:2]
    elif mode == "selector":
        svc = _pair("service", service_mode, service=name)
    history = _batch(svc, _exchange(params, data, "selective")[:2])
    observed = service_decision.preview(history, name, budget=0).summary
    assert fixture.window.trial._outcome(observed) == fixture.window._truth(mode)
    for row in (rows[0], rows[2]):
        result = _decision(params, data, row["svc"])
        assert result["need"] == "slice" and result["target_ready"] == 0
        assert result["selected"] == ["slice"]
    assert before == data


@pytest.mark.parametrize(
    "damage",
    (
        "peer_port",
        "peer_null",
        "wrong_target",
        "missing",
        "alias",
        "name",
        "member",
        "duplicate",
        "extra",
        "port_alias",
        "filter",
        "field",
        "predicate",
        "suffix",
        "second",
        "foreign",
        "bypass",
        "column",
        "outer",
        "caller",
        "count",
        "shape",
    ),
)
@pytest.mark.parametrize("wrapped", (True, False))
def test_exact_suffix_and_field_presence_on_every_row(damage, wrapped):
    params, data, rows = _packet(QUOTE, "shippingservice", "aligned", wrapped)
    target = rows[1]
    expr = params["jq_expr"]
    if damage == "peer_port":
        rows[0]["slicePorts"] = target["slicePorts"]
    if damage == "peer_null":
        rows[0]["slicePorts"] = None
    if damage == "wrong_target":
        target["svc"] = "currencyservice"
    if damage == "missing":
        del target["slicePorts"]
    if damage == "alias":
        target["ports"] = target.pop("slicePorts")
    if damage == "name":
        target["sliceName"] = rows[0]["sliceName"]
    if damage == "member":
        target["members"][0]["ports"] = [8080]
    if damage == "duplicate":
        expr = expr.replace("svc:", "svc:.metadata.name,svc:")
    if damage == "extra":
        target["slicePorts"][0]["extra"] = 1
    if damage == "port_alias":
        expr = expr.replace("name,protocol,port", "name,protocol,port:.other")
    if damage == "filter":
        params["label_selector"] = data["scope"]["label_selector"] = "app=frontend"
    if damage == "field":
        params["field_selector"] = data["scope"]["field_selector"] = "metadata.name!=absent"
    if damage == "predicate":
        expr = expr.replace(".items[] |", '.items[] | select(.metadata.name=="other") |')
    if damage == "suffix":
        expr = expr.replace("else {}", "else {slicePorts:null}")
    if damage == "second":
        expr += cart_slice_fields.suffix("shippingservice")
    if damage == "foreign":
        expr = expr.replace("shippingservice", "frontend")
    if damage == "bypass":
        expr = expr.replace("shippingservice", "cartservice")
    if damage == "column":
        expr = expr.replace("kubernetes.io/service-name", "other", 1)
    if damage == "outer":
        expr = expr.replace("==", "!=", 1)
    if damage == "caller":
        expr = expr.replace("kubernetes.io/service-name", "other")
    if damage == "count":
        data["total_items_processed"] += 1
    if damage == "shape":
        rows[-1] = False
    params["jq_expr"] = expr
    assert service_targets.assess(params, data, [], 1)["state"] != "checked"
    assert endpoint_evidence.summarize(params, data) is None
    check = _decision(params, data, "shippingservice")
    assert check["need"] == "slice" and check["slice_basis"] is None


@pytest.mark.parametrize("values", (None, [], [{"name": None, "port": 50051, "protocol": "TCP"}]))
def test_target_null_empty_and_partial_do_not_inherit_named_ports(values):
    params, data, rows = _packet(QUOTE, "shippingservice", "aligned", False)
    rows[1]["slicePorts"] = values
    summary = _decision(params, data, "shippingservice")
    assert summary["need"] == "slice" and summary["slice_basis"] == 2
    assert summary["target_ready"] == 0


@pytest.mark.parametrize("bad", ("shippingservice ", "other", "frontend", True, None, {}, []))
def test_target_cannot_be_supplied_as_user_text(bad):
    with pytest.raises(ValueError):
        cart_slice_fields.suffix(bad)
    src = messages(_page(*example(CART, "private")))
    if type(bad) is not bool:
        assert (
            dispatch_response.prepare_cart(src, _model(_assistant(_request())), target_only=bad).state
            == "invalid"
        )


@pytest.mark.parametrize("reason,name", _PATHS)
@pytest.mark.parametrize("wrapped", (True, False))
@pytest.mark.parametrize("mode", fixture.caller._MODES)
def test_page_counts_include_every_member_and_only_the_requested_port(reason, name, wrapped, mode):
    params, data, rows = _packet(reason, name, mode, wrapped)
    # A peer may use the same port and address. It has no observed tuple here.
    rows[0]["members"][0]["addresses"] = rows[1]["members"][0]["addresses"]
    rows[0]["svc"] = "paymentservice"
    _, _, number = fixture.window.controls._PORTS[name]
    result = endpoint_evidence.summarize(params, data, target=("grpc", "TCP", number))
    assert result["member_rows"] == result["addressed_members"] == 3
    assert result["ready_addressed"] == 2 + int(mode != "unknown_ready")
    assert result["slices_with_ports"] == 1
    assert result["target_unresolved"] == 2
    assert result["target_ready"] == int(mode not in ("unknown_ready", "slice_port"))
    assert result["target_other"] == int(mode == "slice_port")


@pytest.mark.parametrize("offset,expected", ((0, "ready"), (1, "unchanged"), (100, "unchanged")))
def test_candidate_size_limit_leaves_original_eligible_query_alone(offset, expected):
    history = messages(_page(*example(CART, "private")))
    width = 4096 - len(cart_slice_fields.suffix("cartservice")) + offset
    expr = fixture._broad(False, False)["jq_expr"].ljust(width)
    result = cart_slice_draft.prepare([*history, _assistant(_request(expr))], target_only=True)
    assert result.state == expected
    if result.message:
        assert len(json.loads(result.message["tool_calls"][0]["function"]["arguments"])["jq_expr"]) == 4096
