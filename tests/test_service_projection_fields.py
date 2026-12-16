"""All examples are synthetic. Source paths and returned keys must agree at each level."""

import json
from copy import deepcopy

import pytest
from test_service_projection import PORT
from test_service_projection_guards import base
from test_service_projection_review import sample

from scripts import service_projection_review as audit
from triage import service_field_review as fields
from triage import service_projection

NAME = "name:.metadata.name,"
PAIR = NAME + "selector:.spec.selector,"
TARGET = "sel:.spec.selector,ports:[.spec.ports[]?|{port,target:.targetPort}]"
MANAGED = "managedFields:[.metadata.managedFields[]?|{manager,operation,time,fieldsV1:(.fieldsV1|keys)}]"


def example(case):
    params, data = base()
    row = data["results"][0]
    if case == "alias":
        body = NAME + TARGET
        row["sel"] = row.pop("selector")
        row["ports"] = [{"port": 50051, "target": 50051}]
    elif case == "whole":
        body = PAIR + "port:.spec.ports"
        row["port"] = [dict(PORT)]
    elif case == "unused":
        body = PAIR + "ports:[.spec.ports[]|{port,targetPort,protocol}],type:.type"
        row.update(ports=[{k: v for k, v in PORT.items() if k != "name"}], type=None)
    elif case == "management":
        body = PAIR + "resourceVersion:.metadata.resourceVersion," + MANAGED
        row.update(
            resourceVersion="private",
            managedFields=[
                {"manager": "private", "operation": "private", "time": "private", "fieldsV1": ["private"]}
            ],
        )
    else:
        raise ValueError
    params["jq_expr"] = ".items[]|{" + body + "}"
    return params, data


@pytest.mark.parametrize("wrapped", [True, False])
@pytest.mark.parametrize(
    "case,why,port",
    [
        ("alias", ["selector_alias", "target_alias"], "partial"),
        ("whole", ["ports_alias"], "matches"),
        ("unused", ["null_type"], "partial"),
        ("management", ["management_metadata"], "not_projected"),
    ],
)
def test_only_same_row_fields_are_recovered(case, why, port, wrapped):
    params, data = example(case)
    if wrapped:
        params["jq_expr"] = "[" + params["jq_expr"] + "]"
        data["results"] = [data["results"]]
    before = deepcopy((params, data))
    state, view, reasons = fields.assess(params, data)
    assert (params, data) == before
    assert (state, None) == service_projection.assess(params, data)
    assert reasons == why
    assert view == {
        "items": [
            {
                "service": "shippingservice",
                "selected_app": "paymentservice",
                "expected_app": "shippingservice",
                "changed": True,
                "ports": port,
            }
        ]
    }
    assert "private" not in json.dumps(view)


@pytest.mark.parametrize(
    "case,old,new",
    [
        ("alias", "sel:.spec.selector", "sel:.metadata.labels"),
        ("alias", "sel:.spec.selector", "sel:.spec.selector.app"),
        ("alias", "sel:.spec.selector", "sel:.spec.selector,selector:.spec.selector"),
        ("alias", "sel:.spec.selector", "sel:(.spec.selector//.metadata.labels)"),
        ("alias", "target:.targetPort", "target:.port"),
        ("alias", "target:.targetPort", "target:.targetPort,targetPort"),
        ("alias", "target:.targetPort", "target:.targetPort,target:.targetPort"),
        ("alias", "{port,", "{port:.targetPort,"),
        ("alias", "{port,", "{protocol,"),
        ("alias", NAME, "name:.metadata.labels.app,"),
        ("alias", NAME, NAME + "other:.spec.selector,"),
        ("unused", "type:.type", "type:.status.type"),
        ("whole", "port:.spec.ports", "port:.spec.ports[0]"),
        ("whole", "port:.spec.ports", "port:.spec.ports,ports:.spec.ports"),
        ("management", "fieldsV1|keys", "fieldsV1|length"),
        ("management", "resourceVersion:.metadata.resourceVersion", "resourceVersion:.spec.selector"),
        ("management", "managedFields[]?", "managedFields[]?|select(.manager)"),
    ],
)
def test_alias_or_other_field_does_not_override_conflicting_paths(case, old, new):
    params, data = example(case)
    assert old in params["jq_expr"]
    params["jq_expr"] = params["jq_expr"].replace(old, new)
    assert fields.assess(params, data)[1:] == (None, [])


@pytest.mark.parametrize(
    "case,defect",
    [
        ("management", "shape"),
        ("management", "entry"),
        ("management", "keys"),
        ("unused", "type"),
        ("alias", "target"),
        ("alias", "extra"),
        ("alias", "ports"),
        ("alias", "source"),
        ("whole", "duplicate"),
        ("whole", "field"),
        ("whole", "filter"),
        ("whole", "count"),
        ("whole", "scope"),
        ("whole", "partial"),
        ("alias", "bad_selector"),
    ],
)
def test_one_ambiguous_row_withholds_the_entire_page(case, defect):
    params, data = example(case)
    row = data["results"][0]
    if defect == "shape":
        row["managedFields"] = {}
    elif defect == "entry":
        row["managedFields"][0].pop("manager")
    elif defect == "keys":
        row["managedFields"][0]["fieldsV1"] = [False]
    elif defect == "type":
        row["type"] = "ClusterIP"
    elif defect == "target":
        row["ports"][0].pop("target")
    elif defect == "extra":
        row["ports"][0]["targetPort"] = 50051
    elif defect == "ports":
        row["ports"] = [None]
    elif defect == "source":
        row["ports"][0]["protocol"] = "TCP"
    elif defect == "duplicate":
        data["results"].append(deepcopy(row))
        data["total_items_processed"] = data["matches_found"] = 2
    elif defect == "field":
        params["field_selector"] = data["scope"]["field_selector"] = "metadata.name=frontend"
    elif defect == "filter":
        params["jq_expr"] = params["jq_expr"].replace("[]|", '[]|select(.metadata.name=="frontend")|')
    elif defect == "count":
        data["total_items_processed"] = 2
    elif defect == "scope":
        data["scope"]["api_version"] = "apps/v1"
    elif defect == "partial":
        data["stderr"] = "truncated"
    else:
        row["sel"]["env"] = "private"
    assert fields.assess(params, data)[1:] == (None, [])


def test_standard_page_never_counted_twice():
    raw = sample()
    assert audit.audit(raw, review_fields=True) == audit.audit(raw)
    assert fields.assess(*base()) == (*service_projection.assess(*base()), [])


@pytest.mark.parametrize("case", ["alias", "whole", "management", "unused"])
def test_history_preserves_binding_and_provenance(case):
    from test_endpoint_overlap_review import _exchange

    raw = sample()
    ask, answer, call = _exchange(*example(case), "private-synthetic")
    raw["messages"][-3:-1] = [ask, answer]
    raw["tool_calls"][-1] = call
    (before,) = audit.audit(raw)
    assert "rows" not in before
    (after,) = audit.audit(raw, review_fields=True)
    assert after["state"] == "supplemental" and after["original"] == before["state"]
    assert after["differences"][0]["prior_cart_calls"][0]["call"] == 1
    assert "private" not in json.dumps(after)
    assert audit.audit(raw) == [before]
    call["result"]["tool_call_id"] = "different"
    assert not any(row.get("rows") for row in audit.audit(raw, review_fields=True))


def test_supplement_is_explicit_and_keeps_default_file_intact(tmp_path, monkeypatch, capsys):
    from test_endpoint_overlap_review import _exchange

    raw = sample()
    ask, answer, call = _exchange(*example("management"), "private-synthetic")
    raw["messages"][-3:-1] = [ask, answer]
    raw["tool_calls"][-1] = call
    path = tmp_path / "test.json"
    monkeypatch.setattr(audit.trajectory_cost, "sources", lambda root: [path])
    monkeypatch.setattr(audit.trajectory_cost, "FILES", (path.name,))
    monkeypatch.setattr(audit.holmes_io, "read_response", lambda p: raw)
    assert audit.reproduce()["summary"]["checked_rows"] == 0
    assert audit.main(["--review-fields", "--out", str(path)]) == 0
    report = json.loads(path.read_bytes())
    assert json.loads(capsys.readouterr().out) == report["summary"]
    assert report["summary"]["supplemental_rows"] == report["summary"]["checked_rows"] == 1
    assert report["version"] == 2
    assert "private" not in json.dumps(report)
    assert audit.reproduce()["version"] == 1
