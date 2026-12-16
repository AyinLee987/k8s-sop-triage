"""Identity and port equality require a single paired name/address on each service."""

import json
from copy import deepcopy

import pytest
from test_endpoint_overlap_guards import EXPR, base

from triage import endpoint_overlap as overlap
from triage import endpoint_query as jq

PORT = {"name": "grpc", "protocol": "TCP", "port": 50051}


def _pair(params, data):
    page = overlap.summarize(params, data)
    assert page["ready_members"] >= 2
    (pair,) = page["pairs"]
    assert "fixture-member" not in json.dumps(page) and "192.0.2" not in json.dumps(page)
    return pair


def _ports(expr=".ports"):
    params, data = base()
    params["jq_expr"] = EXPR.replace("endpoints:", f"ports:{expr}, endpoints:")
    for row in data["results"]:
        row["ports"] = [dict(PORT)]
    return params, data


@pytest.mark.parametrize("expr", [".ports", "[.ports[]?|{name,protocol,port}]"])
@pytest.mark.parametrize(
    "change,match",
    [
        ({}, 1),
        ({"name": "http"}, 0),
        ({"protocol": "UDP"}, 0),
        ({"protocol": "other"}, 0),
        ({"port": 8080}, 0),
        ({"port": True}, 0),
        ({"port": 50051.0}, 0),
        ({"port": None}, 0),
        ({"port": 65536}, 0),
    ],
)
def test_same_name_address_does_not_require_same_port_but_port_counts_require_all_fields(expr, change, match):
    params, data = _ports(expr)
    data["results"][0]["ports"][0].update(change)
    assert _pair(params, data) == {
        "services": ["paymentservice", "shippingservice"],
        "expected_same_app": False,
        "shared_targets": 1,
        "with_equal_slice_port": match,
    }


def test_a_numeric_port_alone_is_insufficient():
    params, data = _ports("[.ports[] | .port]")
    for row in data["results"]:
        row["ports"] = [50051]
    assert _pair(params, data)["with_equal_slice_port"] == 0


def test_port_from_another_slice_of_same_service_cannot_complete_a_match():
    params, data = _ports()
    left = deepcopy(data["results"][0])
    data["results"][0]["ports"][0]["port"] = 8080
    left["endpoints"][0]["addr"] = ["192.0.2.18"]
    data["results"].append(left)
    data.update(total_items_processed=3, matches_found=3)
    assert _pair(params, data)["with_equal_slice_port"] == 0
    left["endpoints"][0]["addr"] = ["192.0.2.17"]
    assert _pair(params, data)["with_equal_slice_port"] == 1


@pytest.mark.parametrize("nested,payload", [(".ports", None), ("[.ports[]?|{port,name}]", [])])
def test_projection_of_missing_nested_ports_cannot_supply_the_number(nested, payload):
    params, data = base()
    params["jq_expr"] = "[" + EXPR.replace("ready:", f"port:{nested},ready:") + "]"
    for row in data["results"]:
        row["endpoints"][0]["port"] = deepcopy(payload)
    data.update(results=[data["results"]], matches_found=1)
    assert _pair(params, data)["with_equal_slice_port"] == 0
    data["results"][0][0]["endpoints"][0]["port"] = [PORT]
    assert overlap.summarize(params, data) is None


def test_matching_the_name_in_a_singleton_constructor_is_opt_in_and_requires_one_value():
    params, data = base()
    expr = params["jq_expr"] = EXPR.replace(".targetRef.name", "[.targetRef.name]")
    with pytest.raises(ValueError):
        jq._projection(expr)
    for row in data["results"]:
        member = row["endpoints"][0]
        member["target"] = [member["target"]]
    assert _pair(params, data)["shared_targets"] == 1
    data["results"][0]["endpoints"][0]["target"] *= 2
    assert overlap.summarize(params, data) is None


def test_readiness_is_read_from_conditions_and_never_from_serving():
    params, data = base()
    params["jq_expr"] = EXPR.replace(".conditions.ready", ".conditions").replace(
        ".addresses", "[.addresses[]?]"
    )
    for row in data["results"]:
        row["endpoints"][0]["ready"] = {"ready": True, "serving": True}
    assert _pair(params, data)["shared_targets"] == 1
    data["results"][0]["endpoints"][0]["ready"].pop("ready")
    assert overlap.summarize(params, data)["pairs"] == []


def test_filtered_projection_keeps_the_actual_label_and_never_guesses_it_from_the_regex():
    params, data = base()
    data.update(total_items_processed=12)
    assert overlap.assess(params, data) == ("ambiguous", None)
    params["jq_expr"] = EXPR.replace(
        ".items[] |", '.items[] | select(.metadata.labels["app"]|test("service$")) |'
    )
    assert _pair(params, data)["shared_targets"] == 1
    params["jq_expr"] = params["jq_expr"].replace('"kubernetes.io/service-name"', '"other"')
    assert overlap.assess(params, data) == ("unsupported", None)


def test_two_ipv6_renderings_must_still_match_exactly():
    params, data = base()
    a, b = data["results"]
    a["endpoints"][0]["addr"] = ["2001:db8:0:0:0:0:0:1"]
    b["endpoints"][0]["addr"] = ["2001:db8::1"]
    assert overlap.summarize(params, data)["pairs"] == []
    b["endpoints"][0]["addr"] = ["2001:db8::1%zone"]
    assert overlap.assess(params, data) == ("ambiguous", None)


def test_shared_frontends_are_expected_and_unknown_names_are_never_mapped_by_prefix():
    params, data = base()
    a, b = data["results"]
    a["svc"], b["svc"] = "frontend", "frontend-external"
    assert _pair(params, data)["expected_same_app"]
    b["svc"] = "frontend-copy"
    assert overlap.assess(params, data) == ("ambiguous", None)


@pytest.mark.parametrize("defect", ["missing", "extra", "type", "alias", "list"])
def test_a_mapped_port_object_must_be_possible_for_the_requested_columns(defect):
    params, data = _ports("[.ports[]?|{name,port,protocol,number:.port}]")
    for row in data["results"]:
        row["ports"][0]["number"] = 50051
    assert _pair(params, data)["with_equal_slice_port"] == 1
    port = data["results"][0]["ports"][0]
    if defect == "missing":
        del port["name"]
    elif defect == "extra":
        port["private"] = 1
    elif defect == "type":
        port["number"] = 50051.0
    elif defect == "alias":
        port["number"] = 8080
    else:
        data["results"][0]["ports"] = None
    assert overlap.assess(params, data) == ("ambiguous", None)
