"""Synthetic metadata projections only. Nothing here invokes a tool or jq."""

import json

import pytest
from test_drift_metadata_first import _trace
from test_drift_metadata_rows import _DIRECT, _KEY, _MAP, _ROW, _origin, _page
from test_tool_localization_query import _raw

from scripts import drift_metadata_projection as projection

_BASE = ".items[] | "
_NAME = "name:.metadata.name"
_PATH = '.metadata.annotations["' + _KEY + '"]'
_CONTAINER = "[.spec.template.spec.containers[] | {name,image,resources,env,ports}]"
_FILTER = 'select(.metadata.name|test("private")) | '
_ENV = "[.env[]? | {name:.name,value:.value}]"
_MORE = '[.spec.template.spec.containers[] | {name:.name,tag:(.image|split(":")|last),env:' + _ENV + "}]"


def _read(expr, kind="replicasets"):
    args = {"kind": kind, "namespace": "boutique", "jq_expr": expr}
    item = projection.projection(args)
    assert "private" not in json.dumps(item) and _KEY not in json.dumps(item)
    return item


@pytest.mark.parametrize(
    "path",
    [
        ".metadata.creationTimestamp",
        ".metadata.labels",
        ".metadata.ownerReferences",
        ".spec.template.spec",
        ".spec.template",
        ".spec.replicas",
        _CONTAINER,
        _MORE,
    ],
)
@pytest.mark.parametrize("head", ["", _FILTER, 'select(.metadata.name=="private" or .metadata.name=="b")|'])
def test_paths_outside_the_top_level_annotation_even_if_alias_says_revision(head, path):
    expr = _BASE + head + "{" + _NAME + ",revision:" + path + "}"
    assert _read(expr) == {"target": "not_projected", "selected": bool(head)}


@pytest.mark.parametrize(
    "path",
    [
        ".metadata",
        ".",
        ".metadata.annotations.other",
        '.metadata["annotations"]',
        r'(.metadata.annotations["deployment.kubernetes.io\u002frevision"] // "")',
        "($root.metadata.annotations)",
        "input",
        "[.spec.template.spec.containers[]|{x:input}]",
        _CONTAINER.replace(",ports", ",name"),
        _MORE.replace(".value}", ".value,x:input}"),
        _MORE.replace("split", "sub"),
        _MORE.replace("last", "input"),
        _MORE.replace("value:.value", "value:.value|input"),
        _MORE.replace('":"', r'"\(.metadata.annotations)"'),
        ".metadata.n ame",
        ".metadata.name,revision:.metadata.name",
    ],
)
def test_unknown_shapes_never_imply_an_omission(path):
    expr = _BASE + "{" + _NAME + ",revision:" + path + "}"
    assert _read(expr) == {"target": "unknown"}


@pytest.mark.parametrize(
    "expr",
    [
        _BASE + "{" + _NAME + "} | .",
        _BASE + "{" + _NAME + "} #comment",
        _BASE + "select(input)|{" + _NAME + "}",
        _BASE + "(.metadata | {" + _NAME + "})",
        _BASE + "{" + _NAME + "}" + " " * 4096,
        _BASE + "{name:.metadata.name,x:.spec.template.spec.containers|map(.)}",
    ],
)
def test_unrecognized_structure_is_left_for_review(expr):
    assert _read(expr) == {"target": "unknown"}


def test_maps_and_escaped_keys_must_respect_resource_type():
    assert _read(_MAP) == {"target": "map", "selected": False}
    assert _read(_DIRECT.replace("/revision", r"\u002frevision")) == {"target": "key", "selected": False}
    expr = _BASE + "{" + _NAME + ",m:.metadata.labels}"
    assert _read(expr, "endpointslices")["target"] == "map"
    assert _read(expr, "replicasets")["target"] == "not_projected"
    assert _read(expr, "deployments")["target"] == "unknown"


def test_concurrent_empty_key_and_name_only_projection_are_not_interchangeable():
    absent = _page([dict(_ROW, r=None)])
    name_only = _page([{"name": _ROW["n"]}], _BASE + "{" + _NAME + "}")
    h = _raw([_origin()], [absent, name_only])["messages"]
    for _ in range(2):
        [source] = _trace(h)
        empty, other = source["peers"]
        assert empty["projection"]["target"] == "key" and empty["values"]["nonblank"] == 0
        assert other["projection"]["target"] == "not_projected" and "values" not in other
        h[5:7] = reversed(h[5:7])


def test_bad_echo_cannot_turn_a_request_for_the_key_into_an_observation():
    h = _raw([_origin()], [_page([_ROW])])["messages"]
    h[5]["content"] = h[5]["content"].replace("replicasets", "private", 1)
    [origin] = _trace(h)
    [p] = origin["peers"]
    assert p["state"] == "unverified" and p["projection"]["target"] == "key"
    assert "values" not in p
