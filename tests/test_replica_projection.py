"""R327. Bound count extraction to actual selected ReplicaSet fields."""

from collections import Counter

import pytest

from scripts import replica_projection as p

POS = [4, 2, 3]
NAME = "cartservice-a12345678"


def test_nested_rows_and_count_aliases_are_counted_per_object():
    expr = ".items[] | {name:.metadata.name, replicas:.spec.replicas, status:.status}"
    row = {"name": NAME, "replicas": 0, "status": {"replicas": 1}}
    result = p.project(POS, expr, [[row, [[row]]], {**row, "replicas": None}])
    assert result == {
        "pos": POS,
        "rows": 3,
        "columns": ["spec", "status"],
        "simple": True,
        "filter_only": False,
        "counts": 3,
        "unparsed": 1,
        "sha": p.h.digest(expr),
    }


def test_only_filter_uses_replicas_not_the_template_or_ready_count():
    expr = (
        ".items[] | select(.status.replicas == 0) | "
        "{rs:.metadata.name, spec:.spec.template.spec, ready:(.status.readyReplicas // 0)}"
    )
    result = p.project(POS, expr, [{"rs": NAME, "spec": {}, "ready": 0}])
    assert result["filter_only"] and result["simple"] and result["columns"] == []
    assert result["counts"] == result["unparsed"] == 0
    included = expr.replace("ready:", "desired: .spec.replicas, ready:")
    assert not p.project(POS, included, [])["filter_only"]


def test_whole_spec_and_differently_named_scalar_can_hold_counts():
    expr = "[.items[] | {name:.metadata.name, created:.metadata.creationTimestamp, spec:.spec, n:.status.replicas}] | sort_by(.created)"
    row = {"name": NAME, "created": None, "spec": {"replicas": 0}, "n": None}
    d = p.project(POS, expr, [[row, {**row, "spec": {}, "n": 1}, {**row, "spec": {}}]])
    assert d["simple"] and d["rows"] == 3
    assert d["columns"] == ["spec", "status"] and d["counts"] == d["unparsed"] == 2


def test_quoted_path_and_inner_fields_are_not_outer_columns():
    expr = (
        '.items[] | select(.metadata.name | test(".spec.replicas")) | '
        "{name:.metadata.name, res:[.spec.template.spec.containers[] | "
        '{c:.name, limits:.resources.limits, values:["x,y", "a:b"]}]}'
    )
    row = {"name": NAME, "res": []}
    d = p.project(POS, expr, [row])
    assert d["columns"] == [] and not d["filter_only"]
    assert d["counts"] == d["unparsed"] == 0


def test_formatted_count_is_visible_without_a_parseable_object():
    expr = (
        ".items[] | {name:.metadata.name,created:.metadata.creationTimestamp,"
        r'replicas:.spec.replicas} | "\(.name) created=\(.created) repl=\(.replicas) L[]"'
    )
    line = "object created=t repl=0 L[]"
    d = p.project(POS, expr, [[line]])
    assert not d["simple"] and d["columns"] == ["spec"]
    assert d["counts"] == d["unparsed"] == 1
    with pytest.raises(ValueError):
        p.project(POS, expr, [line.replace("repl=0", "repl=unknown")])


@pytest.mark.parametrize(
    ("expr", "row"),
    [
        ("{n:.spec.replicas}", {"n": True}),
        ("{n:.spec.replicas}", {"n": -1}),
        ("{n:.spec.replicas}", {"n": "1"}),
        ("{a:.spec.replicas,b:.spec.replicas}", {"a": 1, "b": 2}),
        ("{a:.status,a:.spec}", {"a": {}}),
        ("{a:.status}", {"a": 1}),
        ("{a:.status}", {"b": {}}),
        ("{a:(.spec.replicas // 0)}", {"a": 0}),
        ("{n:.spec.replicas} | .n", 1),
    ],
)
def test_unsupported_or_inconsistent_projection_stops_replay(expr, row):
    with pytest.raises(ValueError):
        p.project(POS, ".items[] | " + expr, [row])


def test_verify_blinded_request_inventory():
    from scripts import replica_gap

    archive = replica_gap.verified()["requests"]
    pages = [v for group in archive.values() for v in group]
    assert (len(archive), len(pages)) == (42, 64)
    assert Counter(tuple(v["columns"]) for v in pages) == {
        (): 30,
        ("spec",): 22,
        ("status",): 9,
        ("spec", "status"): 3,
    }
    assert sum(v["simple"] for v in pages) == 63
    assert sum(v["filter_only"] for v in pages) == 2
    assert sum(v["rows"] for v in pages) == 609
    assert sum(v["counts"] for v in pages) == 430
    assert sum(v["unparsed"] for v in pages) == 18
    assert all(not v["unparsed"] for v in pages if v["simple"])
