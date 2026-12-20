"""Restart scope is determined by the queried path and by evidence available at the time."""

import pytest
import restart_scope_replay as replay


def _table(path=replay._FIRST):
    scope = {"namespace": "boutique", "label_selector": None, "field_selector": None}
    params = {
        **scope,
        "kind": "pods",
        "columns": f"RESTARTS:{path},NAME:.metadata.name",
        "filter_pattern": None,
    }
    data = {
        "count": 1,
        "rows": ["0 frontend-a"],
        "header": "RESTARTS  NAME",
        "notes": [],
        "stderr": None,
        "scope": scope,
    }
    return params, data


@pytest.mark.parametrize(
    "path,scope,counts",
    [(replay._FIRST, "first", (0,)), (replay._ALL, "wildcard", (0,)), (replay._ALL, "wildcard", (0, 3))],
)
def test_single_visible_result_does_not_imply_single_container(path, scope, counts):
    params, data = _table(path)
    data["rows"] = [",".join(map(str, counts)) + " frontend-a"]
    result = replay.projection(params, data)
    assert result["scope"] == scope and result["rows"] == {"frontend-a": counts}


@pytest.mark.parametrize(
    "field,value",
    [
        ("count", True),
        ("rows", ["0 0 frontend-a"]),
        ("rows", ["0,1 frontend-a"]),
        ("rows", ["-1 frontend-a"]),
        ("rows", ["<none> frontend-a"]),
        ("rows", ["0\nfrontend-a"]),
        ("rows", ["2147483648 frontend-a"]),
        ("scope", {}),
        ("header", "NAME RESTARTS"),
        ("stderr", "warning"),
    ],
)
def test_unverified_cells_must_not_be_counted(field, value):
    params, data = _table()
    data[field] = value
    with pytest.raises(ValueError):
        replay.projection(params, data)


def test_duplicate_pod_cannot_overwrite_an_earlier_value():
    params, data = _table()
    data.update(count=2, rows=["1 frontend-a", "0 frontend-a"])
    with pytest.raises(ValueError):
        replay.projection(params, data)


def test_only_visible_before_this_batch():
    tables = [
        {"issued": 1, "visible_from": 2, "rows": {"pod-a": (0,)}, "scope": "first"},
        {"issued": 2, "visible_from": 2, "rows": {"pod-b": (0,)}, "scope": "wildcard"},
        {"issued": 3, "visible_from": 3, "rows": {"pod-a": (0, 1)}, "scope": "wildcard"},
    ]
    assert replay.prior(tables, "pod-a", 1) == "unknown"
    assert replay.prior(tables, "pod-a", 2) == "first_only"
    assert replay.prior(tables, "pod-a", 3) == "wildcard_seen"
    assert replay.prior(tables, "pod-c", 3) == "unknown"
