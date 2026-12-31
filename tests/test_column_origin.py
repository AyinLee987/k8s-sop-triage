"""Synthetic jq text and submitted items only. No jq process or archive access."""

import pytest

from scripts.column_origin import REVISION, check
from scripts.quota_signal_input import fields

PASS = dict.fromkeys(("name", "limit", "created", "rev", "copies"), True)
NAME = "cartservice-123456789"
SERVER = {"name": "server", "resources": {"limits": {"cpu": "25m"}}}
ROW = {"name": NAME, "containers": [SERVER]}
PATH = ".spec.template.spec.containers"


def audit(expr, item):
    return check(expr, item, fields(item, expr))


def test_list_projection_with_select_sort_env_and_all_fields():
    query = (
        '[.items[] | select(.metadata.name | startswith("app")) | '
        "{rs:.metadata.name, created:.metadata.creationTimestamp, desired:.status.replicas,"
        'revision:.metadata.annotations["deployment.kubernetes.io/revision"],'
        "res:[.spec.template.spec.containers[] | {n:.name, cpu_l:.resources.limits.cpu,"
        'env:[.env[]? | select(.name=="x,y}||") | {name, value}]}]}] | sort_by(.created)'
    )
    row = {
        "rs": NAME,
        "created": "2026-01-02T00:00:00Z",
        "desired": 0,
        "revision": "3",
        "res": [{"n": "sidecar", "cpu_l": "50m"}, {"n": "server", "cpu_l": "25m"}],
    }
    assert audit(query, row) == PASS
    assert check(query, row, {**fields(row, query), "basis": "spec"}) == {
        **PASS,
        "copies": False,
    }


@pytest.mark.parametrize("wrapper", ["containers", "res", "img"])
@pytest.mark.parametrize("identity", ["name", "n", "c"])
@pytest.mark.parametrize(
    ("alias", "path", "value"),
    [
        ("cpu", ".resources.limits.cpu", "25m"),
        ("cpu_l", '.resources["limits"].cpu', "25m"),
        ("cpu_lim", '."resources".limits.cpu', "25m"),
        ("cpuLim", "(.resources.limits.cpu)", "25m"),
        ("limits", ".resources.limits", {"cpu": "25m"}),
        ("resources", ".resources", SERVER["resources"]),
        ("res", ".resources", SERVER["resources"]),
        ("r", "{limits:.resources.limits}", SERVER["resources"]),
    ],
)
def test_aliases(wrapper, identity, alias, path, value):
    expr = (
        ".items[] | {name:.metadata.name, "
        + wrapper
        + ":["
        + PATH
        + "[] | {"
        + identity
        + ":.name, "
        + alias
        + ":"
        + path
        + "}]}"
    )
    row = {"name": NAME, wrapper: [{identity: "server", alias: value}]}
    assert audit(expr, row) == PASS


@pytest.mark.parametrize(
    ("projection", "item"),
    [
        ("containers:" + PATH, ROW),
        ("containers:" + PATH + "|map({name,image,resources})", ROW),
        ("template:.spec.template", {"template": {"spec": {"containers": [SERVER]}}}),
        ("template:.spec.template.spec", {"template": {"containers": [SERVER]}}),
        ("spec:.spec.template.spec", {"spec": {"containers": [SERVER]}}),
        (
            "spec:.spec.template.spec | {containers:[.containers[] | {name,image,resources}]}",
            {"spec": {"containers": [SERVER]}},
        ),
        (
            '"template":{spec: .spec.template.spec}',
            {"template": {"spec": {"containers": [SERVER]}}},
        ),
    ],
)
def test_nested_container_shorthand(projection, item):
    assert audit('.items[]|{"name":.metadata["name"],' + projection + "}", item) == PASS


@pytest.mark.parametrize(
    "wrong",
    [
        ".resources.requests.cpu",
        ".limits.cpu",
        ".resources.limits.cpu // .resources.requests.cpu",
        ".resources.limits.memory",
        '"25m"',
        ".resources.limits.cpu | tonumber",
        'if .name == "server" then .resources.requests.cpu else .resources.limits.cpu end',
        ".resources.limits.cpu, cpu:.resources.requests.cpu",
    ],
)
def test_unrelated_cpu_fields_cannot_rescue_server(wrong):
    expr = (
        "{name:.metadata.name, cpu:.resources.limits.cpu, containers:["
        + PATH
        + "[] | {name, cpu:"
        + wrong
        + ", env:[.env[] | {cpu:.resources.limits.cpu}]}]}"
    )
    row = {"name": NAME, "containers": [{"name": "server", "cpu": "25m"}]}
    assert audit(expr, row) == {**PASS, "limit": False}


@pytest.mark.parametrize(
    "projection",
    [
        "containers:.spec.containers",
        "containers:[.spec.template.spec.initContainers[]|{name,resources}]",
        "containers:[" + PATH + '[]|{name:"server",resources}]',
        "containers:[" + PATH + "[]|{name:.image,resources}]",
        "containers:[" + PATH + "[]|{name,resources:{limits:.resources.requests}}]",
        "containers:[" + PATH + "[]|{name,resources:.other,extra:.resources}]",
        "containers:[" + PATH + "[]|{name,resources:.other} | {name,resources}]",
    ],
)
def test_unverified_container_or_key(projection):
    assert audit("{name:.metadata.name," + projection + "}", ROW) == {
        **PASS,
        "limit": False,
    }


def test_nested_override_and_cpu_priority_match_extraction():
    row = {**ROW, "spec": {"containers": [SERVER]}}
    assert not audit("{name:.metadata.name,containers:" + PATH + ",spec:.spec}", row)[
        "limit"
    ]
    rival = {"containers": [{**SERVER, "cpu": "25m"}]}
    expr = (
        "{containers:[" + PATH + "[] | {name,resources,cpu:.resources.requests.cpu}]}"
    )
    assert not audit(expr, rival)["limit"]


@pytest.mark.parametrize("key", ["annotations", "ann"])
def test_template_metadata_is_not_rs_metadata(key):
    row = {key: {REVISION: "4"}, "name": NAME, "created": "2026-02-02T00:00:00Z"}
    for prefix, right in ((".metadata", True), (".spec.template.metadata", False)):
        expr = (
            "{name:"
            + prefix
            + ".name, created:"
            + prefix
            + ".creationTimestamp, "
            + key
            + ":"
            + prefix
            + ".annotations}"
        )
        assert audit(expr, row) == {
            **PASS,
            "name": right,
            "created": right,
            "rev": right,
        }


def test_outer_field_controls_even_if_same_alias_elsewhere():
    query = (
        '{name:.metadata.name, nested:{rev:.metadata.annotations["deployment.kubernetes.io/revision"],'
        "replicas:.spec.replicas}, rev:.metadata.generation,replicas:.status.replicas}"
    )
    assert audit(query, {"name": NAME, "rev": "3", "replicas": 0}) == {
        **PASS,
        "rev": False,
        "copies": False,
    }


def test_quoted_revision_and_different_name_alias():
    expr = '{"rs":.metadata.name,"rev":.metadata.annotations["deployment.kubernetes.io/revision"]}'
    assert check(expr, {"rs": NAME, "rev": "3"}, {"rev": 3}) == PASS
    assert not check(expr.replace(".annotations", ".labels"), {"rev": "3"}, {"rev": 3})[
        "rev"
    ]
    assert not check(expr, {"rs": NAME, "name": NAME}, {})["name"]


@pytest.mark.parametrize(
    "bad",
    [
        ".items[]|.spec.template|{name:.metadata.name}",
        ".items[]|{name:.metadata.name}|.name = .something",
        ".items[]|{name:.metadata.name,name:.spec.name}",
        '.items[]|{name:"fake", memo:"name:.metadata.name"}',
        ".items[]|{name:.metadata.name",
        ".items[]|{name:.metadata.name} # trailing",
        ".items[]|{name:.metadata.name} | .other",
    ],
)
def test_unsupported_projections_are_not_trusted(bad):
    assert audit(bad, {"name": NAME}) == {**PASS, "name": False}
    assert check(bad, {}, {}) == PASS


@pytest.mark.parametrize(
    "prefix",
    [
        '[.items[] | select(.metadata.name | startswith("app"))] | .[]',
        '[ .items[] | select(.spec.replicas==1) | select(.metadata.name != "a|b") ] | .[]',
        ".items | sort_by(.metadata.creationTimestamp) | .[]",
        ".items|sort_by( .metadata.name ) | .[]",
    ],
)
def test_filtered_or_sorted_items_keep_all_sources(prefix):
    expr = (
        prefix
        + " | {name:.metadata.name, containers:"
        + PATH
        + ",desired:.spec.replicas}"
    )
    assert audit(expr, {**ROW, "desired": 1}) == PASS


@pytest.mark.parametrize(
    "prefix",
    [
        "[.items[] | .spec.template] | .[]",
        '[.items[] | select(.metadata.name) | .metadata.name = "x"] | .[]',
        "[.items[] | select(.metadata.name), .spec] | .[]",
        "[.items[] | select(.metadata.name)] | .[0]",
        "[.items[] | select(.metadata.name)] | .[] | .spec.template",
        ".items | map(.spec.template) | sort_by(.metadata.name) | .[]",
        '.items | sort_by(.metadata.name) | .[] | .metadata.name = "x"',
        ".items | sort_by(.metadata.name) | .[0]",
        ".items | sort_by(.spec.template.metadata.name) | .[]",
        ".items | sort_by(.metadata.name, .metadata.uid) | .[]",
    ],
)
def test_intermediate_transform_or_unknown_list_shape(prefix):
    assert not audit(prefix + "|{name:.metadata.name}", {"name": NAME})["name"]


def projected_spec(step):
    return (
        ".items[] | select(.status.replicas == 1) | "
        "{rs:.metadata.name, spec:(.spec.template.spec | " + step + ")}"
    )


def test_only_literal_env_valuefrom_deletion_in_spec():
    row = {"rs": NAME, "spec": {"containers": [SERVER]}}
    expr = projected_spec("del( .containers[] .env[]? .valueFrom )")
    assert audit(expr, row) == PASS
    # A deletion performed on another root is outside the supported syntax.
    changed = expr.replace(".spec.template.spec |", ".spec.template |")
    assert not audit(changed, row)["limit"]


@pytest.mark.parametrize(
    "step",
    [
        "del(.containers[].name)",
        "del(.containers[].resources)",
        "del(.containers[].resources.limits.cpu)",
        "del(.containers[0])",
        "del(.containers[])",
        "del(.containers[].env[]?.valueFrom,.containers[0])",
        "del(.containers[].env[]?.valueFrom) | del(.containers[].resources)",
        "del(.containers[].env[]?.valueFrom) | .containers |= reverse",
        'del(.containers[].env[]?.valueFrom) | .containers[].name = "server"',
        "del(.containers[].env[]?.valueFrom // .containers[].resources)",
        "del(.containers[].env[]?.otherField)",
        "del(.containers[].env[]?.valueFrom) | .",
    ],
)
def test_no_other_deletion_or_spec_rewrite_is_accepted(step):
    row = {"rs": NAME, "spec": {"containers": [SERVER]}}
    assert audit(projected_spec(step), row) == {**PASS, "limit": False}
