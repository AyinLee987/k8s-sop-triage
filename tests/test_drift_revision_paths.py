"""Do not infer evidence from a key name. Reject unsupported siblings before dispatch."""

import pytest
from test_drift_metadata_projection import (
    _BASE,
    _CONTAINER,
    _FILTER,
    _MORE,
    _NAME,
    _PATH,
)

from scripts import revision_path_controls as controls
from triage import metadata_projection as projection


def _read(body, head="", **args):
    expr = _BASE + head + "{" + body + "}"
    return projection.revision_request(
        {"jq_expr": expr, "kind": "replicasets", "namespace": "sample", **args}
    )


@pytest.mark.parametrize("head", ["", _FILTER, 'select(.metadata.name=="x" or .metadata.name=="y")|'])
@pytest.mark.parametrize("extra", [_CONTAINER, _MORE, ".metadata.name", ".spec.template", ".spec.replicas"])
def test_sibling_checked_on_its_own_and_next_to_a_key_or_map(head, extra):
    for suffix, kind in (("", "not_projected"), (",k:" + _PATH, "key"), (",k:.metadata.annotations", "map")):
        info = _read("revision:" + extra + suffix, head)
        assert info == {"target": kind, "selected": bool(head)}
        assert "private" not in str(info)


@pytest.mark.parametrize(
    "extra",
    [
        "empty",
        "input",
        ".metadata",
        ".",
        ".metadata.annotations",
        "(" + _PATH + " // null)",
        "(.metadata.annotations|to_entries)",
        ".metadata.labels | .other",
        ".metadata.annotations[.metadata.name]",
        ".metadata.annotations[$x]",
        ".metadata.annotations.other",
        ".metadata.namespace | empty",
        "[.spec.template.spec.containers[]|{v: input}]",
        ".metadata.creation Timestamp",
        ".metadata.name,extra:.metadata.uid",
        ".metadata.name,(" + _PATH + "):.metadata.uid",
        ".metadata.name} | {k:.metadata.name",
        ".metadata.name,keys: keys",
    ],
)
def test_do_not_keep_a_partial_positive_when_other_output_unknown(extra):
    assert _read("k:" + _PATH + ",extra:" + extra) is None


@pytest.mark.parametrize(
    "head", [". as $root | ", ".metadata | ", "select(.metadata.annotations)|", "select(true)|"]
)
def test_unknown_input_binding_must_abstain(head):
    assert _read("k:" + _PATH, head) is None


def test_distinct_target_bad_fields_and_oversized_inputs():
    assert _read(_NAME, kind="deployments") is None
    assert _read(_NAME, extra="unexpected") is None
    assert _read(_NAME, jq_expr=None) is None
    assert _read(_NAME + " " * 4096) is None
    assert projection.revision_request(None) is None


def test_reference_control_requires_real_objects_and_an_isolated_revision_change():
    row = {"name": "cart-a", "revision": "7"}
    assert controls._observed([row] * 5) == "not_projected"
    with pytest.raises(ValueError):
        controls._observed([row, row, dict(row, revision="x"), row, row])
    with pytest.raises(ValueError):
        controls._observed([None] * 5)
