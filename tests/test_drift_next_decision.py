"""Closed, synthetic conversations. Never use an answer or later page to grade a prior reply."""

import json
from copy import deepcopy

import pytest
from test_drift_metadata_rows import _ROW, _origin, _page
from test_endpoint_port_fields import need, page
from test_endpoint_query import ITERATE, query
from test_table_columns import _REDUCED, _REPAIRED, _service, _table
from test_tool_followup_log import example
from test_tool_localization_query import _raw

from scripts import drift_next_decision as audit


def _check(raw):
    before = deepcopy(raw)
    windows, record = audit.audit(raw["messages"], raw["tool_calls"])
    assert before == raw
    assert all(
        word not in json.dumps(record)
        for word in (
            "private",
            "7654321",
            "metadata.",
            "2026-",
            "tool_call_id",
            "boutique",
            "jq_expr",
            "deployment.kubernetes",
        )
    )
    return windows, record


def _one(*batches):
    _, record = _check(_raw(*batches))
    assert len(record["rows"]) == 1
    return record["rows"][0]


def test_first_decision_is_not_the_first_eventual_match():
    row = _one([_origin()], [_origin(namespace="another")], [_page([_ROW])])
    assert row["peers"] == []
    assert row["first_values"] == [{"turn": 3, "issued": 3, "visible_from": 4}]


def test_only_same_selector_values_count_and_later_rows_cannot_replace_initial_nulls():
    row = _one([_origin()], [_page([dict(_ROW, r=None)])], [_page([_ROW])])
    (peer,) = row["peers"]
    assert peer["state"] == "nonempty" and peer["projection"] == "key" and "values" not in peer
    assert row["first_values"][0]["issued"] == 3
    changed = _one([_origin(label="app=private")], [_page([_ROW])])
    (peer,) = changed["peers"]
    assert peer["selectors_changed"] and "values" not in peer and changed["first_values"] == []


def test_two_origins_in_one_batch_share_one_sighting_even_with_reordered_receipts():
    raw = _raw([_origin(), _origin()], [_page([_ROW])])
    h = raw["messages"]
    i, j, _ = [i for i, m in enumerate(h) if m["role"] == "tool"]
    h[i], h[j] = h[j], h[i]
    raw["tool_calls"].reverse()
    windows, record = _check(raw)
    assert windows["batches"][0]["issued"] == [1, 2] and record["calls"] == [3]
    for row in record["rows"]:
        (p,) = row["peers"]
        assert p["mode"] == "switch" and p["values"] == p["matched_rows"] == 1
        assert p["issued"] == 3 and p["archive"] == 1
    stats = audit.counts([record])
    assert stats["links"] == stats["switch_values"] == 2 and stats["distinct_calls"] == 1


def test_nonempty_and_not_projected_can_coexist_with_a_concurrent_success():
    other = _page([{"name": "private"}], ".items[] | {name:.metadata.name}")
    raw = _raw([_origin()], [other, _page([_ROW])])
    raw["messages"][-3:-1] = reversed(raw["messages"][-3:-1])
    _, record = _check(raw)
    a, b = record["rows"][0]["peers"]
    assert a["state"] == "nonempty" and a["projection"] == "not_projected" and "values" not in a
    assert b["values"] == 1
    assert audit.counts([record])["missing_projection"] == 1


def test_later_complete_endpoint_page_cannot_overwrite_first_batch():
    source = query(need("{port,protocol}"), err=ITERATE)
    partial = page(".port", [8080])
    full = page("{protocol,port}", [{"port": 8080, "protocol": "TCP"}])
    row = _one([source], [partial], [full])
    (peer,) = row["peers"]
    assert peer["missing"] == ["protocol"] and peer["issued"] == 2


def test_dropped_columns_have_data_even_without_the_repaired_projection():
    row = _one(
        [_service()], [_table("services", _REDUCED, count=2)], [_table("services", _REPAIRED, count=1)]
    )
    (peer,) = row["peers"]
    assert peer["state"] == "nonempty" and peer["relation"] == "drop_columns"


def test_conditional_comparison_of_invalid_arguments_stays_conditional():
    _, record = _check(example())
    (peer,) = record["rows"][0]["peers"]
    assert peer["conditional"] and not peer["repeat"]


def test_no_next_tool_and_no_issue_are_different():
    _, answer = _check(_raw([_origin(), _page([_ROW])]))
    assert answer["calls"] == [] and answer["rows"][0]["peers"] == []
    assert audit.counts([answer])["next_answer"] == 1
    assert _check(_raw([_page([_ROW])]))[1] is None


def test_archive_cannot_substitute_a_forged_result():
    raw = _raw([_origin()], [_page([_ROW])])
    raw["tool_calls"][1]["result"]["data"] += "changed"
    with pytest.raises(ValueError):
        _check(raw)
