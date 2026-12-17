"""Constrain matched service labels without inventing names for unprojected slices."""

import json
from copy import deepcopy

import pytest
from test_endpoint_overlap_guards import base

from triage import endpoint_overlap, service_targets

_KEY = "kubernetes.io/service-name"
_SERVICE = f'.metadata.labels["{_KEY}"]'


def _assess(*, fields=None, labels=None, predicate="", names=None, count=2, total=None, alias=None):
    params, data = base()
    for key, value in (("field_selector", fields), ("label_selector", labels)):
        params[key] = data["scope"][key] = value
    data.update(results=data["results"][:count], matches_found=count, total_items_processed=total or count)
    if names:
        extra = "slice:.metadata.name,"
        if alias is not None:
            extra += "again:.metadata.name,"
        params["jq_expr"] = params["jq_expr"].replace("{svc:", "{" + extra + "svc:")
        for row, name in zip(data["results"], names, strict=True):
            row["slice"] = name
            if alias is not None:
                row["again"] = alias
    if predicate:
        params["jq_expr"] = params["jq_expr"].replace("| {", f"| select({predicate}) | {{", 1)
    initial = deepcopy((params, data))
    state, view = endpoint_overlap.assess(params, data)
    ports = service_targets.assess(params, data, [], 3)
    assert (params, data) == initial and (state == "checked") == (ports["state"] == "checked")
    assert bool(view) == bool(ports["items"])
    assert "private-" not in json.dumps([view, ports])
    return view


@pytest.mark.parametrize(
    "fields,ok",
    [
        ("metadata.namespace=boutique,metadata.name==private-slice", True),
        ("metadata.name!=private-slice", False),
        ("metadata.name=private-other", False),
        ("metadata.namespace!=boutique", False),
        ("metadata.name=private-slice,metadata.name!=private-slice", False),
        ("metadata.name=private-slice,metadata.name=private-other", False),
        ("metadata.name=private-slice,metadata.namespace!=other", True),
        ("metadata.uid=private-id", False),
    ],
)
def test_scoped_names_and_namespace(fields, ok):
    assert bool(_assess(fields=fields, count=1, names=["private-slice"])) is ok


def test_cardinality_at_api_and_after_filter_are_independent():
    one = '.metadata.name=="private-a"'
    assert _assess(fields="metadata.name=private-a", count=1, total=1, predicate=one)
    assert not _assess(fields="metadata.name=private-a", count=1, total=2, predicate=one)
    assert _assess(count=1, total=2, predicate=one)
    assert not _assess(predicate=one)
    assert not _assess(predicate=one + " or " + one)
    assert not _assess(fields="metadata.name!=private-a", count=1, predicate=one)
    assert not _assess(fields="metadata.name=private-b", count=1, predicate=one)
    assert not _assess(names=["private-a", "private-a"])
    assert not _assess(count=1, names=["private-a"], alias="private-b")
    assert _assess(count=1, names=["private-a"], alias="private-a")


def test_mixed_disjunction_uses_each_rows_actual_slice_name_if_available():
    expr = f'{_SERVICE}=="shippingservice" or .metadata.name=="private-b"'
    assert _assess(predicate=expr, names=["private-a", "private-b"])
    assert not _assess(predicate=expr, names=["private-b", "private-a"])
    assert _assess(predicate=expr)
    assert not _assess(fields="metadata.name!=private-b", predicate=expr)
    assert not _assess(predicate=expr.replace("shippingservice", "cartservice"))
    assert _assess(predicate=expr.replace("shippingservice", r"shippingser\u0076ice"))


@pytest.mark.parametrize(
    "pattern,ok",
    [
        ("shippingservice|paymentservice", True),
        ("^shipping|paymentservice$", True),
        ("service$", True),
        ("^shippingservice$", False),
        ("paymentservice|cartservice", False),
        ("^service", False),
        (".*service", False),
        ("service|", False),
    ],
)
def test_literal_tests_never_invoke_saved_regular_expressions(pattern, ok):
    assert bool(_assess(predicate=f'{_SERVICE}|test("{pattern}")')) is ok


@pytest.mark.parametrize(
    "selector,ok",
    [
        (_KEY + "=shippingservice", True),
        (_KEY + " == shippingservice", True),
        (_KEY + "!=shippingservice", False),
        (_KEY + "!=cartservice", True),
        (_KEY + "=shippingservice," + _KEY + "!=shippingservice", False),
        (_KEY + "=paymentservice", False),
        (_KEY, True),
        ("!" + _KEY, False),
    ],
)
def test_constraints_are_conjunctive_with_the_direct_projection(selector, ok):
    assert bool(_assess(labels=selector, count=1, predicate=f'{_SERVICE}=="shippingservice"')) is ok
