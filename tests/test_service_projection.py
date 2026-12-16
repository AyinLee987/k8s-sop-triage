"""Test against the pinned public demo manifest and generated responses only."""

import json
from pathlib import Path

import pytest
import yaml
from test_service_projection_guards import EXPR, base

from triage import service_projection as svc

PORT = {"port": 50051, "targetPort": 50051, "name": "grpc", "protocol": "TCP"}


def with_ports(ports, expr=".spec.ports"):
    params, data = base()
    params["jq_expr"] = EXPR[:-1] + ",ports:" + expr + "}"
    data["results"][0]["ports"] = ports
    return params, data


def test_all_service_mappings_are_locked_to_the_pinned_manifest():
    source = Path(__file__).resolve().parents[1] / "boutique/kubernetes-manifests-v0.10.3.yaml"
    docs = yaml.safe_load_all(source.read_text(encoding="utf8"))
    rows = []
    for doc in docs:
        if not doc or doc["kind"] != "Service":
            continue
        name, spec = doc["metadata"]["name"], doc["spec"]
        assert doc["apiVersion"] == "v1" and spec["selector"] == {"app": svc.expected_app(name)}
        (port,) = spec["ports"]
        assert port.get("protocol", "TCP") == "TCP"
        assert svc._PORTS[name] == (port["name"], port["port"], port["targetPort"])
        rows.append({"name": name, "selector": spec["selector"], "ports": [{"protocol": "TCP", **port}]})
    assert len(rows) == len(svc._PORTS) == 12
    params, data = with_ports([])
    data.update(results=rows, matches_found=len(rows), total_items_processed=len(rows))
    checks = svc.summarize(params, data)["items"]
    assert [r["service"] for r in checks] == sorted(svc._PORTS)
    assert all(r["ports"] == "matches" and not r["changed"] for r in checks)
    assert next(r["selected_app"] for r in checks if r["service"] == "frontend-external") == "frontend"


@pytest.mark.parametrize(
    "ports,expected",
    [
        ([PORT], "matches"),
        ([{**PORT, "nodePort": 31000}], "matches"),
        ([{**PORT, "targetPort": 8080}], "different"),
        ([{**PORT, "port": 80}], "different"),
        ([{**PORT, "name": "other-private"}], "different"),
        ([{**PORT, "protocol": "UDP"}], "different"),
        ([{**PORT, "protocol": "other-private"}], "unresolved"),
        ([{**PORT, "targetPort": "grpc"}], "unresolved"),
        ([{**PORT, "targetPort": True}], "unresolved"),
        ([{**PORT, "port": 50051.0}], "unresolved"),
        ([{**PORT, "port": 0}], "unresolved"),
        ([{**PORT, "port": 65536}], "unresolved"),
        ([{"port": 50051, "targetPort": 50051}], "unresolved"),
        ([PORT, PORT], "unresolved"),
        ([None], "unresolved"),
        ([], "unresolved"),
        (None, "unresolved"),
    ],
)
def test_port_comparison_is_independent_of_selector(ports, expected):
    (item,) = svc.summarize(*with_ports(ports))["items"]
    assert item == {
        "service": "shippingservice",
        "selected_app": "paymentservice",
        "expected_app": "shippingservice",
        "changed": True,
        "ports": expected,
    }
    assert "private" not in json.dumps(item)


@pytest.mark.parametrize(
    "keys",
    [
        ["port", "targetPort"],
        ["port", "targetPort", "name"],
        ["port", "targetPort", "protocol"],
        list(PORT),
    ],
)
@pytest.mark.parametrize("optional", ["", "?"])
def test_mapped_projection_compares_only_the_observed_fields(keys, optional):
    shape = "[.spec.ports[]" + optional + "|{" + ",".join(keys) + "}]"
    row = {k: PORT[k] for k in keys}

    def check():
        return svc.summarize(*with_ports([row], shape))

    assert check()["items"][0]["ports"] == ("matches" if len(keys) == 4 else "partial")
    row["targetPort"] = 8080
    assert check()["items"][0]["ports"] == "different"
    row.pop("port")
    assert check() is None
    row.update(port=50051, unexpected="private")
    assert check() is None


@pytest.mark.parametrize(
    "expr",
    [
        "[.spec.ports[]|{port:.targetPort,targetPort:.port}]",
        "[.spec.ports[]|{targetPort, port:50051}]",
        "[.spec.ports[]|{targetPort, port, port}]",
        ".status.ports",
        "[.spec.ports[]|{port}]",
    ],
)
def test_transformed_or_ambiguous_columns_reject_the_whole_projection(expr):
    assert svc.summarize(*with_ports([PORT], expr)) is None


@pytest.mark.parametrize(
    "select",
    [
        'select(.metadata.name|test("shipping"))',
        'select(.metadata.name=="shippingservice")',
        'select(.metadata.name=="shippingservice" or .metadata.name=="frontend")',
    ],
)
def test_filter_can_remove_rows_but_never_supplies_a_value(select):
    params, data = base()
    data.update(total_items_processed=5)
    assert svc.assess(params, data) == ("ambiguous", None)
    params["jq_expr"] = (
        "[.items | .[] | " + select + " | " + EXPR.split("|")[1][:-1] + ", labels: .metadata.labels}]"
    )
    data["results"][0]["labels"] = {"app": "private-label"}
    data["results"] = [data["results"]]
    (item,) = svc.summarize(params, data)["items"]
    assert item["changed"] and item["ports"] == "not_projected" and "private" not in json.dumps(item)
