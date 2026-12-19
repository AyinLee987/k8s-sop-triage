"""Contradictory metadata cannot take the first value slot or authorize a revision note."""

import pytest
from test_decision_ports import _selector
from test_drift_endpoint_followup import _drive
from test_drift_metadata_followup import _DIRECT, _KEY, _first, query
from test_drift_metadata_observer import _next
from test_drift_metadata_rows import _KEY as _REV
from test_drift_metadata_rows import _origin, _page
from test_drift_revision_notes import _copy, _last


def _scoped(item, selector):
    return _selector(item, "label_selector", selector, selector)


def _slice(selector, *values, whole=False):
    expr = _DIRECT if not whole else _DIRECT.replace('["' + _KEY + '"]', "")
    rows = [{"name": f"private-{i}", "value": {_KEY: v} if whole else v} for i, v in enumerate(values)]
    return _scoped(query(expr, rows), selector)


@pytest.mark.parametrize("whole", [True, False])
@pytest.mark.parametrize(
    "suffix", ["=frontend", "==frontend", "!=payments", " in (frontend,api)", " notin (payments,other)"]
)
def test_wrong_service_does_not_consume_first_value_even_after_a_matching_row(whole, suffix):
    selector = _KEY + suffix
    drive = _drive(
        [_first(label=selector)],
        [_slice(selector, "frontend", "payments", whole=whole)],
        [_slice(selector, "frontend", whole=whole)],
    )
    assert not _next(drive)
    [a] = _next(drive)
    assert a["first_attempt"] and a["issued"] == 2 and not a["first_value"] and "values" not in a
    [b] = _next(drive)
    assert not b["first_attempt"] and b["first_value"] and b["issued"] == 3


@pytest.mark.parametrize("reverse", [True, False])
def test_parallel_value_can_survive_its_contradictory_neighbor(reverse):
    selector = _KEY + "=frontend"
    drive = _drive(
        [_first(label=selector)],
        [_slice(selector, "payments"), _slice(selector, "frontend")],
        reverse=reverse,
    )
    assert not _next(drive)
    assert [(p["issued"], p["first_value"]) for p in _next(drive)] == [(2, False), (3, True)]


@pytest.mark.parametrize(
    "selector,labels,ok",
    [
        ("app=frontend", {"app": "payments"}, False),
        ("app=frontend", {"app": "frontend"}, True),
        ("app=frontend", {}, False),
        ("app", None, False),
        ("app", {"app": ""}, True),
        ("!app", {"app": ""}, False),
        ("!app", None, True),
        ("app=", {}, False),
        ("app=", {"app": ""}, True),
        ("app!=frontend", {}, True),
        ("app notin (payments,other)", {"app": "payments"}, False),
        ("app in (frontend,api),tier=web", {"app": "frontend", "tier": "db"}, False),
        ("app in (frontend,api),tier=web", {"app": "api", "tier": "web"}, True),
        ("app=frontend", {"app": "frontend", "extra": 3}, False),
    ],
)
def test_replica_revision_note_requires_consistent_visible_labels(selector, labels, ok):
    q = _page([{"tags": labels}], ".items[]|{tags:.metadata.labels}")
    o, h, old = _last([_origin(label=selector)], [_scoped(q, selector)])
    assert old is None and (_copy(o, h) is not None) == ok


def test_conflicting_label_map_aliases_cannot_both_be_true():
    q = _page(
        [{"one": {"app": "api"}, "two": {"app": "web"}}],
        ".items[]|{one:.metadata.labels,two:.metadata.labels}",
    )
    o, h, _ = _last([_origin()], [q])
    assert _copy(o, h) is None


@pytest.mark.parametrize(
    "other,ok",
    [
        ('.metadata.labels["app"]', False),
        (".metadata.labels.app", False),
        ('.metadata.labels["app.kubernetes.io/name"]', True),
        ('.spec.template.metadata.labels["app"]', True),
        ('"app"', True),
    ],
)
def test_only_actual_label_paths_constrain_a_revision_receipt(other, ok):
    expr = (
        '.items[]|select(.metadata.name=="private-a")|{before:"app",r:.metadata.annotations["'
        + _REV
        + '"],aux:'
        + other
        + ',after:"other"}'
    )
    row = {"before": "app", "r": "7", "aux": "app" if other == '"app"' else "payments", "after": "other"}
    selector = "app=frontend"
    drive = _drive([_origin(label=selector)], [_scoped(_page([row], expr), selector)])
    assert not _next(drive)
    [page] = _next(drive)
    assert page["first_value"] == ok


@pytest.mark.parametrize(
    "selector,whole,ok",
    [
        ("app=frontend", False, True),
        ("app=frontend", True, False),
        ("!" + _KEY, False, False),
        ("!" + _KEY, True, False),
        ("app=frontend,app=payments", False, False),
    ],
)
def test_dont_infer_missing_siblings_from_one_visible_key(selector, whole, ok):
    drive = _drive([_first(label=selector)], [_slice(selector, "frontend", whole=whole)])
    assert not _next(drive)
    [page] = _next(drive)
    assert page["first_value"] == ok
