"""Synthetic Service-to-slice history, with no live requests or stored investigations."""

import json
from copy import deepcopy

import pytest
from test_endpoint_overlap_guards import base as slices
from test_endpoint_overlap_review import _exchange
from test_service_projection_guards import base as services

FRONT = "frontend"
PORT = {"name": "http", "protocol": "TCP", "port": 80, "targetPort": 8080}
EXPR = (
    '.items[]|{svc:.metadata.labels["kubernetes.io/service-name"],'
    "e:[.endpoints[]?|{a:.addresses,r:.conditions.ready}],p:.ports}"
)


def _service(cid, name=FRONT, app=FRONT, ports="full"):
    params, data = services()
    row = {"name": name, "selector": {"app": app}}
    if ports != "absent":
        expr = ".spec.ports"
        value = PORT.copy()
        if ports == "partial":
            expr = "[.spec.ports[]?|{port,targetPort}]"
            value = {"port": 80, "targetPort": 8080}
        elif ports == "different":
            value["targetPort"] = 9090
        elif ports == "unresolved":
            value["targetPort"] = "private-port"
        params["jq_expr"] = params["jq_expr"][:-1] + ",ports:" + expr + "}"
        row["ports"] = [value]
    data["results"] = [row]
    return _exchange(params, data, cid)


def history(order="prior", *, swapped=False, name=FRONT, app=FRONT, ports="full", reverse=False):
    """One Service lookup and two frontend slices in a single EndpointSlice reply."""
    query, a, service = _service("private-service", name, app, ports)
    params, data = slices()
    params["jq_expr"] = EXPR
    data["results"] = [
        {
            "svc": FRONT,
            "e": [{"a": [f"192.0.2.{i + 1}"], "r": (i == 0) != swapped}],
            "p": [{"name": "http", "protocol": "TCP", "port": number}],
        }
        for i, number in enumerate((8080, 9090))
    ]
    lookup, b, page = _exchange(params, data, "private-endpoints")
    wait = {"role": "assistant", "content": "private-delay"}
    if order == "same_decision":
        query["tool_calls"].extend(lookup["tool_calls"])
        turns = [query, b, a]
    else:
        turns = {
            "prior": [query, a, lookup, b],
            "future": [lookup, b, query, a],
            "while_pending": [lookup, query, a, wait, b],
            "late": [query, lookup, b, wait, a],
        }[order]
    final = '{"root_causes":[]}'
    return {
        "messages": [*turns, {"role": "assistant", "content": final}],
        "result": final,
        "tool_calls": [page, service] if reverse else [service, page],
        "prompt_version": "v4",
    }


def _inspect(raw):
    from triage.service_targets import inspect

    before = deepcopy(raw)
    result = inspect(raw)
    assert raw == before and result["version"] == 1
    text = json.dumps(result, allow_nan=False)
    for secret in (
        "192.0.2.",
        "private-",
        "kubernetes.io",
        ".metadata",
        ".spec.",
        "8080",
        "9090",
        "tool_call_id",
    ):
        assert secret not in text
    return result


def _item(raw, position=None):
    result = _inspect(raw)
    assert result["state"] == "ready"
    (row,) = result["rows"]
    assert row["state"] == "checked"
    if position:
        assert (row["call"], row["turn"], row["visible_from"]) == position
    (item,) = row["items"]
    assert item["service"] == FRONT
    return item


@pytest.mark.parametrize("swapped", [False, True])
@pytest.mark.parametrize("app", [FRONT, "cartservice"])
def test_ready_member_must_belong_to_the_slice_with_the_target_port(swapped, app):
    item = _item(history(swapped=swapped, app=app))
    assert item["mapping"] == "verified" and item["service_calls"] == [1]
    assert item["selector"] == ("matches" if app == FRONT else "different")
    counts = item["counts"]
    assert counts["ready_addressed"] == 1 and counts["target_unresolved"] == 0
    assert (counts["target_ready"], counts["target_other"]) == (int(not swapped), int(swapped))


@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize(
    "order,turn,visible",
    [("prior", 2, 3), ("same_decision", 1, 2), ("while_pending", 1, 4), ("late", 2, 3), ("future", 1, 2)],
)
def test_service_evidence_is_cut_off_when_the_slice_reply_becomes_visible(reverse, order, turn, visible):
    item = _item(history(order, reverse=reverse), (1 if reverse else 2, turn, visible))
    if order in ("future", "late"):
        assert item["mapping"] == "no_service" and item["selector"] == "unknown"
        assert not item["service_calls"] and item["counts"] is None
    else:
        assert item["service_calls"] == [2 if reverse else 1] and item["counts"]["target_ready"] == 1


@pytest.mark.parametrize("second", [FRONT, "cartservice"])
def test_visible_observations_are_ordered_by_reply_visibility_then_call(second):
    raw = history(reverse=True)
    query, reply, saved = _service("private-another", app=second)
    raw["messages"][:0] = [query, reply]
    raw["tool_calls"].append(saved)
    item = _item(raw)
    assert item["service_calls"] == [3, 2]
    if second != FRONT:
        assert item["mapping"] == item["selector"] == "conflict" and item["counts"] is None
    else:
        assert item["mapping"] == "verified" and item["counts"]["target_ready"] == 1
    first, a, other, b = raw["messages"][:4]
    first["tool_calls"].extend(other["tool_calls"])
    raw["messages"][:4] = [first, a, b]
    assert _item(raw)["service_calls"] == [2, 3]


@pytest.mark.parametrize(
    "ports,expected",
    [
        ("different", "different"),
        ("absent", "incomplete"),
        ("partial", "incomplete"),
        ("unresolved", "unresolved"),
    ],
)
def test_require_complete_and_matching_service_port_mapping(ports, expected):
    item = _item(history(ports=ports))
    assert item["mapping"] == expected and item["selector"] == "matches" and item["counts"] is None


def test_selector_and_port_equality_cannot_substitute_for_the_exact_service():
    item = _item(history(name="frontend-external"))
    assert item["mapping"] == "no_service" and item["service_calls"] == [] and item["counts"] is None


@pytest.mark.parametrize("damage", ["archive", "echo", "return_code"])
def test_unverified_service_reply_cannot_supply_a_target(damage):
    raw = history()
    reply = raw["messages"][1]
    if damage == "archive":
        result = raw["tool_calls"][0]["result"]
        result["data"] = result["data"].replace("8080", "9090")
    elif damage == "echo":
        reply["content"] = reply["content"].replace("boutique", "elsewhere", 1)
    else:
        reply["return_code"] = 1
    item = _item(raw)
    assert item["mapping"] == "no_service" and item["counts"] is None and item["service_calls"] == []
