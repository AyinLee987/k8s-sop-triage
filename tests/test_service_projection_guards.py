"""A Service selector is useful only with its own name in the same projected row."""

from copy import deepcopy

import pytest

EXPR = ".items[] | {name: .metadata.name, selector: .spec.selector}"


def base():
    """One completely synthetic successful core/v1 reply and its requested parameters."""
    scope = {"namespace": "boutique", "field_selector": None, "label_selector": None}
    params = {"kind": "services", "jq_expr": EXPR, **scope}
    data = {
        "scope": {**scope, "resource": "services", "api_version": "v1"},
        "results": [{"name": "shippingservice", "selector": {"app": "paymentservice"}}],
        "matches_found": 1,
        "total_items_processed": 1,
        "notes": [],
        "stderr": None,
    }
    return params, data


def _summary(params, data):
    from triage import service_projection

    before = deepcopy((params, data))
    result = service_projection.summarize(params, data)
    assert (params, data) == before
    return result


@pytest.mark.parametrize("wrapped", [False, True])
def test_direct_projection_preserves_the_pair_with_either_stream_shape(wrapped):
    params, data = base()
    if wrapped:
        params["jq_expr"] = "[" + EXPR + "]"
        data["results"] = [data["results"]]
    view = _summary(params, data)
    assert isinstance(view, dict) and view["items"]


@pytest.mark.parametrize(
    "expr",
    [
        '.items[] | {name: "shippingservice", selector: .spec.selector}',
        '.items[] | {name: .metadata.name, selector: {app: "paymentservice"}}',
        '.items[] | {name: ("shipping" + "service"), selector: .spec.selector}',
        '.items[] | {name: .metadata.name, selector: (.spec.selector // {app: "paymentservice"})}',
        ".items[] | {name: .metadata.labels.app, selector: .spec.selector}",
        ".items[] | {name: .metadata.name, selector: .metadata.labels}",
        ".items[] | {name, selector}",
        ".items[] | {name: .metadata.name, name: .metadata.name, selector: .spec.selector}",
        ".items[] | {name: .metadata.name, selector: .spec.selector, selector: .spec.selector}",
        ".items[] | {(.metadata.labels.key): .metadata.name, selector: .spec.selector}",
        ".items[] | {name: .metadata.name, selector: .spec[.metadata.labels.key]}",
        ".items[] as $a | .items[] | {name: $a.metadata.name, selector: .spec.selector}",
        ".items[] | {name: .metadata.name, selector: .spec.selector} | .selector = .other",
        ".items | {name: .[0].metadata.name, selector: .[1].spec.selector}",
    ],
)
def test_result_shaped_like_a_pair_does_not_certify_a_transformation(expr):
    params, data = base()
    params["jq_expr"] = expr
    assert _summary(params, data) is None


@pytest.mark.parametrize("field,alias", [("name", "svc"), ("selector", "target")])
def test_matching_an_alias_in_both_request_and_result_is_insufficient(field, alias):
    params, data = base()
    params["jq_expr"] = EXPR.replace(field + ":", alias + ":")
    row = data["results"][0]
    row[alias] = row.pop(field)
    assert _summary(params, data) is None


@pytest.mark.parametrize("app", ["shippingservice", "paymentservice"])
def test_even_duplicate_rows_that_agree_are_not_two_distinct_services(app):
    params, data = base()
    data["results"].append({"name": "shippingservice", "selector": {"app": app}})
    data["matches_found"] = data["total_items_processed"] = 2
    assert _summary(params, data) is None


@pytest.mark.parametrize(
    "change",
    [
        {"selector": {"app": "paymentservice", "version": "blue"}},
        {"selector": {"app": "unknown-workload"}},
        {"selector": {"app": ["paymentservice"]}},
        {"selector": None},
        {"selector": {}},
        {"selector": {"app": "paymentservice "}},
        {"name": "other-namespace/shippingservice"},
        {"unrequested": True},
    ],
)
def test_ambiguous_or_out_of_scope_rows_cannot_supply_a_mapping(change):
    params, data = base()
    data["results"][0].update(change)
    assert _summary(params, data) is None


@pytest.mark.parametrize(
    "defect",
    ["api", "namespace", "resource", "notes", "stderr", "count", "processed"],
)
def test_unverified_query_scope_or_partial_output_is_not_evidence(defect):
    params, data = base()
    if defect == "api":
        data["scope"]["api_version"] = "apps/v1"
    elif defect == "namespace":
        data["scope"]["namespace"] = params["namespace"] = "elsewhere"
    elif defect == "resource":
        data["scope"]["resource"] = params["kind"] = "pods"
    elif defect == "notes":
        data["notes"] = ["partial"]
    elif defect == "stderr":
        data["stderr"] = "incomplete"
    elif defect == "count":
        data["matches_found"] = True
    else:
        data["total_items_processed"] = 0
    assert _summary(params, data) is None
