"""Closed batch and archive controls for read-only metadata follow-ups."""

import json
from copy import deepcopy

import pytest
from test_decision_log_time import _time
from test_decision_ports import _selector
from test_drift_endpoint_followup import _drive
from test_drift_metadata_consistency import _slice
from test_drift_metadata_followup import _DIRECT, _ENTRY, _first, query
from test_drift_metadata_rows import _ROW, _origin, _page
from test_drift_verified_prompt import _boundaries
from test_tool_localization_query import _raw

from scripts import drift_stream_replay
from triage import decision_drift


def _read(o, h, *, compacted=False):
    saved = deepcopy((o.current, o.first_verified, h))
    result = o.first_metadata_followup(h, compacted=compacted)
    assert saved == (o.current, o.first_verified, h)
    assert all(
        t not in json.dumps(result)
        for t in (
            "private",
            "metadata.",
            "7654321",
            "tool_call_id",
            "2026-",
            "jq_expr",
            "boutique",
        )
    )
    return result


def _next(drive):
    o, h, _ = next(drive)
    return _read(o, h)["pages"]


def test_first_jq_must_not_be_displaced_by_a_table_and_later_value_can_be_separate():
    wrong = _page([{"name": "private"}], ".items[] | {name:.metadata.name}")
    drive = _drive([_origin(), _page([_ROW])], [_origin()], [wrong], [_page([_ROW])], [_page([_ROW])])
    assert _next(drive) == _next(drive) == []
    [a] = _next(drive)
    assert (a["prior_issued"], a["issued"], a["turn"], a["visible_from"]) == (1, 4, 3, 4)
    assert a["state"] == "nonempty" and a["projection"] == "not_projected"
    assert a["first_attempt"] and not a["first_value"] and "values" not in a
    [b] = _next(drive)
    assert b["issued"] == 5 and not b["first_attempt"] and b["first_value"]
    assert b["values"]["nonblank"] == 1 and b["values"]["named"]
    assert _next(drive) == []


@pytest.mark.parametrize("reverse", [True, False])
def test_all_ties_and_empty_value_are_retained_without_moving_recognition_earlier(reverse):
    raw = _raw([_origin(), _origin()], [_page([dict(_ROW, r=None)]), _page([_ROW])], [_page([_ROW])])
    h = raw["messages"]
    if reverse:
        h[-5:-3] = reversed(h[-5:-3])
        raw["tool_calls"].reverse()
    batches = [_read(o, rows) for o, rows, _ in _boundaries(h)]
    assert [len(b["pages"]) for b in batches] == [0, 4, 0]
    assert [
        (p["issued"], p["prior_issued"], p["first_value"], p["values"]["nonblank"])
        for p in batches[1]["pages"]
    ] == [(3, 1, False, 0), (3, 2, False, 0), (4, 1, True, 1), (4, 2, True, 1)]
    expected = decision_drift.locate(h, compacted=False)
    counts = drift_stream_replay.check_metadata_batches(batches, expected, h, raw["tool_calls"])
    assert counts["metadata_links"] == 4 and counts["metadata_pages"] == 2
    batches[1]["pages"][0]["first_value"] = True
    with pytest.raises(ValueError):
        drift_stream_replay.check_metadata_batches(batches, expected, h, raw["tool_calls"])


def test_selection_change_and_original_filter_never_prove_the_prior_objects():
    drive = _drive([_origin(label="app=private", pattern="private")], [_page([_ROW])])
    assert _next(drive) == []
    [p] = _next(drive)
    assert p["changed_selectors"] == ["label_selector"] and p["original_filter"]
    assert p["state"] == "nonempty" and not p["first_value"] and "values" not in p


def test_same_tool_echo_and_boundary_checks_are_required_before_the_next_model_input():
    drive = _drive([_origin()], [_page([_ROW])])
    assert not _next(drive)
    o, h, _ = next(drive)
    assert _read(o, h[:-1]) is None and _read(o, h, compacted=True) is None
    result = _read(o, h)
    assert result["pages"][0]["first_value"]
    old = deepcopy(h)
    old[-1]["content"] += "changed"
    assert _read(o, old) is None
    result["pages"].clear()
    assert len(_read(o, h)["pages"]) == 1


def test_damaged_echo_still_marks_first_attempt_and_never_earns_credit():
    h = _raw([_origin()], [_page([_ROW])], [_page([_ROW])])["messages"]
    h[5]["content"] = h[5]["content"].replace("replicasets", "private", 1)
    drive = _boundaries(h)
    assert not _next(drive)
    [attempt] = _next(drive)
    assert attempt["state"] == "unverified" and attempt["first_attempt"] and "values" not in attempt
    [found] = _next(drive)
    assert found["first_value"] and not found["first_attempt"]


@pytest.mark.parametrize("version,ok", [("discovery.k8s.io/v1", True), ("v1", False)])
def test_service_label_and_api_version(version, ok):
    drive = _drive([_first()], [query(_DIRECT, [_ENTRY], version=version)])
    assert not _next(drive)
    [p] = _next(drive)
    assert p["resource"] == "endpointslices" and p["first_value"] == ok
    assert ("values" in p) == ok


@pytest.mark.parametrize(
    "field",
    [
        "metadata.name=private-a",
        "metadata.name==private-a",
        "metadata.namespace=boutique,metadata.name=private-a",
    ],
)
@pytest.mark.parametrize(
    "target,total,ok", [("private-a", 1, True), ("private-b", 1, False), ("private-a", 2, False)]
)
def test_anonymous_slice_still_has_to_satisfy_the_single_name_scope(field, target, total, ok):
    expr = (
        '.items[] | select(.metadata.name=="' + target + '") | '
        '{value:.metadata.labels["kubernetes.io/service-name"]}'
    )
    q = _selector(_slice(expr, {"value": "private-web"}, total=total), "field_selector", field, field)
    drive = _drive([_first(field=field)], [q])
    assert not _next(drive)
    [p] = _next(drive)
    assert p["state"] == "nonempty" and p["first_value"] == ok
    assert ("values" in p) == ok


def test_anonymous_jq_cannot_return_two_objects_under_one_literal_name():
    expr = '.items[] | select(.metadata.name=="private-a") | {value:.metadata.labels["kubernetes.io/service-name"]}'
    q = query(expr, [{"value": "private-web"}] * 2)
    drive = _drive([_first()], [q])
    assert not _next(drive)
    [p] = _next(drive)
    assert p["state"] == "nonempty" and "values" not in p and not p["first_value"]


def test_do_not_promote_a_later_metadata_problem_or_a_different_namespace():
    for drive in (
        _drive([_time()], [_origin()], [_page([_ROW])]),
        _drive([_origin(namespace="other")], [_page([_ROW])]),
    ):
        assert all(_read(o, h)["pages"] == [] for o, h, _ in drive)
