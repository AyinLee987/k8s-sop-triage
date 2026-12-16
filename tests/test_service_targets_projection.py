"""Only synthetic Service observations and per-slice endpoint projections."""

import json
from copy import deepcopy

import pytest
from test_endpoint_overlap_guards import base

LABEL = '.metadata.labels["kubernetes.io/service-name"]'
EXPR = ".items[] | {svc:" + LABEL + ",e:[.endpoints[]?|{a:.addresses,r:.conditions.ready}],p:.ports}"
HTTP = {"name": "http", "protocol": "TCP", "port": 8080}
GRPC = {"name": "grpc", "protocol": "TCP", "port": 50051}


def _slice(service="frontend", port=HTTP, ip="192.0.2.1", ready=True):
    return {"svc": service, "e": [{"a": [ip], "r": ready}], "p": [dict(port)]}


def _page(*rows):
    params, data = base()
    params["jq_expr"] = EXPR
    rows = list(rows) or [_slice()]
    data.update(matches_found=len(rows), total_items_processed=len(rows), results=rows)
    return params, data


def _assess(params, data):
    from triage.service_targets import assess

    items = {
        s: {"service": s, "selected_app": s, "ports": "matches", "changed": False, "expected_app": s}
        for s in ("frontend", "paymentservice")
    }
    services = [({"call": 1, "visible_from": 2}, items)]
    before = deepcopy((params, data, services))
    view = assess(params, data, services, 3)
    assert (params, data, services) == before
    assert view["state"] in {"checked", "unsupported", "ambiguous", "unverified"}
    if view["state"] != "checked":
        assert not view.get("items")
    text = json.dumps(view, allow_nan=False)
    assert all(key not in text for key in ("192.0.2.", ".addresses", ".metadata.labels", "private-label"))
    return {item["service"]: item for item in view.get("items", [])}


def _no_match(params, data):
    assert all(not item["counts"]["target_ready"] for item in _assess(params, data).values())


@pytest.mark.parametrize("change", [{}, {"port": 80}, {"protocol": "UDP"}, {"name": "grpc"}])
def test_require_the_full_target_tuple_not_the_service_port(change):
    item = _assess(*_page(_slice(port=HTTP | change)))["frontend"]
    assert (item["selector"], item["mapping"], item["service_calls"]) == ("matches", "verified", [1])
    counts = item["counts"]
    assert counts["ready_addressed"] == 1
    assert counts["target_ready"] == int(not change)
    assert counts["target_other"] == int(bool(change))
    assert counts["target_unresolved"] == 0


def test_aliases_get_their_meaning_from_projected_sources():
    params, data = _page()
    params["jq_expr"] = (
        ".items[] | {owner:" + LABEL + ",members:[.endpoints[]?|{ips:.addresses,up:.conditions.ready}],"
        "ports:[.ports[]?|{n:.port,key:.name,transport:.protocol}]}"
    )
    data["results"] = [
        {
            "owner": "frontend",
            "members": [{"ips": ["192.0.2.1"], "up": True}],
            "ports": [{"key": "http", "transport": "TCP", "n": 8080}],
        }
    ]
    assert _assess(params, data)["frontend"]["counts"]["target_ready"] == 1


def test_numeric_projection_cannot_establish_name_and_protocol():
    params, data = _page()
    params["jq_expr"] = EXPR.replace("p:.ports", "p:[.ports[]?|.port]")
    data["results"][0]["p"] = [8080]
    counts = _assess(params, data)["frontend"]["counts"]
    assert counts["ready_addressed"] == counts["target_unresolved"] == 1
    assert counts["target_ready"] == counts["target_other"] == 0


def test_no_borrowing_a_target_port_from_a_different_slice_or_service():
    params, data = _page(
        _slice(port=GRPC), _slice(ready=False, ip="192.0.2.2"), _slice("paymentservice", HTTP, "192.0.2.3")
    )
    items = _assess(params, data)
    for name in ("frontend", "paymentservice"):
        counts = items[name]["counts"]
        assert counts["target_ready"] == 0 and counts["target_other"] == 1


@pytest.mark.parametrize(
    "source", ['.metadata.labels["private-label"]', ".metadata.name", LABEL + ",again:" + LABEL]
)
def test_matching_literal_in_predicate_cannot_authorize_an_ambiguous_or_wrong_service_field(source):
    params, data = _page()
    expr = EXPR.replace(LABEL, source)
    params["jq_expr"] = expr.replace(".items[] |", f'.items[] | select({LABEL}=="frontend") |')
    if "again" in source:
        data["results"][0]["again"] = "frontend"
    assert not _assess(params, data)


@pytest.mark.parametrize("issue", ["namespace", "version", "resource", "note", "count", "stderr"])
def test_only_complete_discovery_v1_endpoint_slices_in_boutique(issue):
    params, data = _page()
    if issue == "namespace":
        params["namespace"] = data["scope"]["namespace"] = "other"
    elif issue == "version":
        data["scope"]["api_version"] = "discovery.k8s.io/v1beta1"
    elif issue == "resource":
        params["kind"] = data["scope"]["resource"] = "endpoints"
    elif issue == "note":
        data["notes"] = ["partial"]
    elif issue == "count":
        data["matches_found"] = 2
    else:
        data["stderr"] = "private-label"
    assert not _assess(params, data)


@pytest.mark.parametrize("ready", [False, None, 1, "true", {"serving": True}])
def test_only_explicit_ready_counts(ready):
    _no_match(*_page(_slice(ready=ready)))


@pytest.mark.parametrize("issue", ["flat", "serving", "no_address", "no_ready", "no_port", "float"])
def test_incomplete_or_misleading_projection_never_establishes_a_target(issue):
    params, data = _page()
    row = data["results"][0]
    if issue == "flat":
        params["jq_expr"] = EXPR.replace(
            "e:[.endpoints[]?|{a:.addresses,r:.conditions.ready}]",
            "a:[.endpoints[]?.addresses[]?],r:[.endpoints[]?.conditions.ready]",
        )
        row.pop("e")
        row.update(a=["192.0.2.1"], r=[True])
    elif issue == "serving":
        params["jq_expr"] = EXPR.replace(".conditions.ready", ".conditions.serving")
    elif issue == "no_address":
        row["e"][0]["a"] = []
    elif issue == "no_ready":
        row["e"][0].pop("r")
    elif issue == "no_port":
        row.pop("p")
    else:
        row["p"][0]["port"] = 8080.0
    _no_match(params, data)


@pytest.mark.parametrize("field,value", [("protocol", "other"), ("name", "bad port name")])
def test_bad_port_does_not_become_evidence_for_an_alternative_target(field, value):
    assert not _assess(*_page(_slice(port=HTTP | {field: value})))


@pytest.mark.parametrize("service", ["frontend", "paymentservice", "private-label"])
def test_filter_must_agree_with_the_projected_label(service):
    params, data = _page()
    params["label_selector"] = data["scope"]["label_selector"] = "kubernetes.io/service-name=" + service
    assert bool(_assess(params, data)) == (service == "frontend")


@pytest.mark.parametrize("bad", ["192.0.2.999", "name", "fe80::1%eth0", "", None, 1234])
def test_malformed_addresses_cannot_be_counted_as_ready(bad):
    assert not _assess(*_page(_slice(ip=bad)))
