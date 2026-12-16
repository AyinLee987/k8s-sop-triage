"""Only a literal name/address match on explicitly ready endpoints can show overlap."""

import json
from copy import deepcopy

import pytest

_KEY = "kubernetes.io/service-name"
_LABEL = f'.metadata.labels["{_KEY}"]'
_IP = "192.0.2.17"
_TARGET = "fixture-member-6b987cf7d8-9rtpc"
EXPR = (
    '.items[] | {svc: .metadata.labels["kubernetes.io/service-name"], '
    "endpoints: [.endpoints[]? | {addr: .addresses, ready: .conditions.ready, target: .targetRef.name}]}"
)


def _member(ip=_IP, target=_TARGET, ready=True):
    return {"addr": [ip], "ready": ready, "target": target}


def base():
    """One synthetic discovery/v1 page. The target name is not a Pod UID."""
    scope = {"namespace": "boutique", "field_selector": None, "label_selector": None}
    params = {"kind": "endpointslices", "jq_expr": EXPR, **scope}
    data = {
        "scope": {**scope, "resource": "endpointslices", "api_version": "discovery.k8s.io/v1"},
        "results": [
            {"svc": "shippingservice", "endpoints": [_member()]},
            {"svc": "paymentservice", "endpoints": [_member()]},
        ],
        "matches_found": 2,
        "total_items_processed": 2,
        "notes": [],
        "stderr": None,
    }
    return params, data


def _pairs(params, data):
    from triage.endpoint_overlap import summarize

    before = deepcopy((params, data))
    result = summarize(params, data)
    assert (params, data) == before
    if result is None:
        return []
    assert isinstance(result, dict) and isinstance(result["pairs"], list)
    text = json.dumps(result)
    for private in (_TARGET, _IP, "fixture-other", "192.0.2.18", ".metadata.labels", ".targetRef.name"):
        assert private not in text
    return result["pairs"]


@pytest.mark.parametrize("reverse", [False, True])
def test_two_services_share_a_ready_name_address_pair_in_either_row_order(reverse):
    params, data = base()
    if reverse:
        data["results"].reverse()
    assert _pairs(params, data)


@pytest.mark.parametrize(
    "predicate",
    [
        "",
        f'select({_LABEL} | test("shippingservice|paymentservice")) | ',
        f'select({_LABEL} == "shippingservice" or {_LABEL} == "paymentservice") | ',
        f'select(.metadata.name == "{_KEY}") | ',
    ],
)
def test_service_label_key_must_belong_to_the_projection_not_a_filter(predicate):
    params, data = base()
    wrong = EXPR.replace(_KEY, "app")
    params["jq_expr"] = wrong.replace(".items[] | ", ".items[] | " + predicate)
    assert not _pairs(params, data)


@pytest.mark.parametrize(
    "source,substitute",
    [
        (_LABEL, ".metadata.name"),
        (_LABEL, '.metadata.labels["kubernetes.io/service-name "]'),
        (_LABEL, '.metadata.labels["kubernetes.io/" + "service-name"]'),
        (_LABEL, '"shippingservice"'),
        (_LABEL, _LABEL + ", svc: .metadata.name"),
        (".addresses", f'["{_IP}"]'),
        (".conditions.ready", "true"),
        (".conditions.ready", ".conditions.serving"),
        (".conditions.ready", "(.conditions.ready // true)"),
        (".targetRef.name", f'"{_TARGET}"'),
        (".targetRef.name", ".hostname"),
        (".targetRef.name", ".nodeName"),
        (".targetRef.name", ".targetRef.name, target: .hostname"),
        (".endpoints[]? |", ".endpoints[]? as $a | .endpoints[]? |"),
        (".items[] |", ".items[] as $other | .items[] |"),
    ],
)
def test_matching_json_cannot_certify_unrelated_paths_or_transformations(source, substitute):
    params, data = base()
    params["jq_expr"] = EXPR.replace(source, substitute)
    assert not _pairs(params, data)


@pytest.mark.parametrize("field", ["ready", "addr"])
def test_swapping_aliases_in_the_request_breaks_the_result_binding(field):
    params, data = base()
    params["jq_expr"] = (
        EXPR.replace("target:", "temp:").replace(field + ":", "target:").replace("temp:", field + ":")
    )
    assert not _pairs(params, data)


@pytest.mark.parametrize(
    "replacement",
    [
        [_member(ip="192.0.2.18")],
        [_member(target="fixture-other")],
        [_member(ip="192.0.2.18"), _member(target="fixture-other")],
        [_member(ready=False), _member(ip="192.0.2.18", target="fixture-other")],
        [],
    ],
)
@pytest.mark.parametrize("side", [0, 1])
def test_readiness_name_and_address_cannot_be_borrowed_from_a_different_member(side, replacement):
    params, data = base()
    data["results"][side]["endpoints"] = deepcopy(replacement)
    assert not _pairs(params, data)


@pytest.mark.parametrize("ready", [False, None, 1, 1.0, "true", [], {}])
def test_ready_requires_an_explicit_boolean_true(ready):
    params, data = base()
    data["results"][1]["endpoints"][0]["ready"] = ready
    assert not _pairs(params, data)


@pytest.mark.parametrize(
    "field,value",
    [
        ("addr", []),
        ("addr", _IP),
        ("addr", [None]),
        ("addr", ["not-an-ip"]),
        ("addr", ["192.0.2.999"]),
        ("addr", ["192.0.2.17/24"]),
        ("addr", ["192.0.2.17 "]),
        ("addr", [123]),
        ("target", ""),
        ("target", "   "),
        ("target", None),
        ("target", [_TARGET]),
        ("target", 1),
    ],
)
def test_repeating_invalid_values_on_both_sides_does_not_create_overlap(field, value):
    params, data = base()
    for row in data["results"]:
        row["endpoints"][0][field] = deepcopy(value)
    assert not _pairs(params, data)


@pytest.mark.parametrize("service", ["shippingservice", "not-in-manifest", "", None, ["paymentservice"]])
def test_two_slices_must_identify_distinct_known_services(service):
    params, data = base()
    data["results"][1]["svc"] = service
    assert not _pairs(params, data)


@pytest.mark.parametrize("field", ["svc", "endpoints", "target", "addr", "ready"])
def test_missing_projection_field_is_not_evidence(field):
    params, data = base()
    row = data["results"][0]
    if field in row:
        del row[field]
    else:
        del row["endpoints"][0][field]
    assert not _pairs(params, data)


@pytest.mark.parametrize(
    "change",
    ["api", "resource", "namespace", "scope", "selector", "notes", "stderr", "count", "processed"],
)
def test_incomplete_or_unverified_single_page_is_not_evidence(change):
    params, data = base()
    if change == "api":
        data["scope"]["api_version"] = "discovery.k8s.io/v1beta1"
    elif change == "resource":
        data["scope"]["resource"] = params["kind"] = "endpoints"
    elif change == "namespace":
        data["scope"]["namespace"] = params["namespace"] = "elsewhere"
    elif change == "scope":
        data["scope"] = None
    elif change == "selector":
        data["scope"]["label_selector"] = "app=fixture"
    elif change == "notes":
        data["notes"] = ["truncated"]
    elif change == "stderr":
        data["stderr"] = "partial"
    elif change == "count":
        data["matches_found"] = 2.0
    else:
        data["total_items_processed"] = 1
    assert not _pairs(params, data)
