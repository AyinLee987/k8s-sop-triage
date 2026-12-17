"""A null guarded projection preserves facts about members, never a port match."""

import json
from copy import deepcopy

import pytest
from test_endpoint_overlap_guards import base
from test_endpoint_overlap_review import _exchange
from test_endpoint_query import ITERATE, query
from test_service_decision import _NAME, _batch, _page, _pair
from test_tool_coach_query import _prefix

from triage import (
    endpoint_overlap,
    endpoint_slice_preview,
    service_decision,
    service_requirements,
    service_targets,
)

_PORTS = "if (.ports == null) then (null) else [.ports[] | {name,protocol,port}] end"
_HTTP = [{"name": "http", "protocol": "TCP", "port": 8080}]


def _guarded(ports, ready, *, whole=False, wrapped=False):
    params, data = _page("slice")
    params["jq_expr"] = params["jq_expr"].replace("[.ports[]? | {name,protocol,port}]", _PORTS)
    if whole:
        params["jq_expr"] = params["jq_expr"].replace(".conditions.ready", ".conditions")
    for row in data["results"]:
        row["ports"] = ports
        for item in row["members"]:
            item["ready"] = {"ready": ready} if whole else ready
    if wrapped:
        params["jq_expr"] = "[" + params["jq_expr"] + "]"
        data["results"] = [data["results"]]
    return params, data


def _review(pair, *, old=False):
    before = deepcopy(pair)
    reply = _exchange(*pair, "guarded")[:2]
    history = list(_pair("service")) + (_batch(_pair("slice")) if old else []) + list(reply)
    result = service_decision.preview(history, _NAME, budget=1).summary
    assert pair == before
    for private in ("jq_expr", "8080", "TCP", "192.0", "tool_call_id", "metadata", "boutique"):
        assert private not in json.dumps(result)
    return result


@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize("whole", [False, True])
@pytest.mark.parametrize("ready", [True, False, None])
@pytest.mark.parametrize("ports", [None, [], _HTTP])
def test_only_missing_port_information_stays_unresolved(wrapped, whole, ready, ports):
    pair = _guarded(ports, ready, whole=whole, wrapped=wrapped)
    plan = _review(pair)
    valid = bool(ready and ports)
    assert plan["target_ready"] == int(valid)
    assert plan["slice_basis"] == 2 and len(plan["evidence"]["slice"]) == 1
    assert plan["need"] == ("matched" if valid else "slice" if ready else "review_members")
    event = {"call": 2, "turn": 2, "visible_from": 3}
    (item,) = service_requirements._page(event, pair, [])["items"]
    assert item["reference"] == {
        "ready_addressed": int(ready is True),
        "target_ready": int(valid),
        "target_other": 0,
        "target_unresolved": int(ready is True and not ports),
    }
    prior = _review(pair, old=True)
    assert prior["need"] == ("conflict" if ready is False else "matched")
    assert prior["target_ready"] == (None if ready is False else 1)


@pytest.mark.parametrize("value", [None, False, "", {}, [{}], [{"port": 8080}]])
def test_null_exception_does_not_relax_ordinary_array_or_malformed_object_checks(value):
    params, data = _guarded(value, True)
    if value is None:
        params["jq_expr"] = params["jq_expr"].replace(_PORTS, "[.ports[]? | {name,protocol,port}]")
    assert service_targets.assess(params, data, [], 1) == {"state": "ambiguous", "items": []}
    assert _review((params, data))["evidence"]["slice"] == []


@pytest.mark.parametrize("null_side", [0, 1])
@pytest.mark.parametrize("second", [_HTTP, [], None])
def test_null_ports_do_not_erase_the_observed_address_overlap(null_side, second):
    params, data = base()
    params["jq_expr"] = params["jq_expr"].replace("{svc:", "{p:" + _PORTS + ",svc:")
    data["results"][null_side]["p"] = None
    data["results"][1 - null_side]["p"] = second
    result = endpoint_overlap.summarize(params, data)
    (pair,) = result["pairs"]
    assert pair["shared_targets"] == 1 and pair["with_equal_slice_port"] == 0


@pytest.mark.parametrize("ports", [None, [], _HTTP])
def test_actual_preview_can_be_consumed_by_the_service_comparison(ports):
    source = '.items[] | {svc:.metadata.labels["kubernetes.io/service-name"],members:[.endpoints[]? | {addresses:.addresses,ready:.conditions.ready,ports:[.ports[] | {name,protocol,port}]}]}'
    bad = query(source, err=ITERATE)
    history = _prefix([bad])
    (preview,) = endpoint_slice_preview.at_decision(history)
    assert preview.summary["added_name"]
    params, data = _guarded(ports, True)
    expected = params["jq_expr"].replace("],ports:", "],sliceName:.metadata.name,ports:")
    assert preview.params == {**params, "label_selector": None, "jq_expr": expected}
    data["scope"]["label_selector"] = None
    data["results"][0]["sliceName"] = "frontend-one"
    plan = _review((preview.params, data))
    assert plan["need"] == ("matched" if ports else "slice")
    assert plan["slice_basis"] == 2
