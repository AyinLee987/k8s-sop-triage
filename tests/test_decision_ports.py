"""Distinguish an unsafe access from an identified failed operation in separate turns."""

import json
from copy import deepcopy

import pytest
from test_endpoint_query import ADDRESS, BAD_IP, IP, OK
from test_endpoint_retry import (
    BOTH,
    FINAL,
    GUARDED,
    ITERATE,
    PARTIAL,
    PORTS,
    _record,
    query,
)

from triage import decision_drift


def _read(*turns):
    history = _record(*turns)["messages"]
    before = deepcopy(history)
    report = decision_drift.locate(history, compacted=False)
    assert report and history == before
    rows = report.get("port_checks", [])
    actual = []
    for i, m in enumerate(history):
        if m["role"] == "assistant":
            step = decision_drift.pending(history[: i + 1], compacted=False)
            for record in step.get("port_checks", []):
                assert record.get("visible_from", record["turn"]) == step["turn"]
                actual.append(record)
    assert actual == rows
    assert all(
        word not in repr(rows)
        for word in ("boutique", "Cannot iterate", "ip", "metadata", "tool_call_id", "items", "8080")
    )
    return rows


def _failure(expr=GUARDED):
    return query(expr, err=ITERATE)


def test_ambiguous_first_call_not_promoted_to_repeat_by_a_specific_second_reply():
    old = [_failure(PARTIAL)]
    new = [_failure()]
    before, first, next_step, after = _read(old, new)
    assert before == {
        "stage": "draft",
        "turn": 1,
        "issued": 1,
        "iterators": ["endpoints", "addresses", "nested_ports"],
    }
    assert first == {
        "stage": "reply",
        "turn": 1,
        "issued": 1,
        "visible_from": 2,
        "state": "ambiguous",
        "possible_sources": before["iterators"],
    }
    assert next_step == {
        "stage": "draft",
        "issued": 2,
        "turn": 2,
        "iterators": ["nested_ports"],
        "prior": [1],
        "prior_state": "ambiguous",
    }
    assert after == {
        "stage": "reply",
        "turn": 2,
        "issued": 2,
        "visible_from": 3,
        "state": "located",
        "possible_sources": ["nested_ports"],
    }
    changed = _read(old, [query(GUARDED, err=BAD_IP)])
    assert changed == [before, first, next_step]
    h = _record(old, new)["messages"]
    report = decision_drift.locate(h, compacted=False)
    assert report["first"] == report["first_issue"] == []
    assert len(report["errors"]) == 2
    assert decision_drift.pending(h, compacted=True) is None


def test_prior_address_error_is_not_a_port_witness():
    submitted, reply = _read([query(BOTH, err=BAD_IP)], [_failure()])
    assert "prior" not in submitted and reply["issued"] == 2


def test_simultaneous_receipts_only_support_a_shared_conclusion_and_use_issue_order():
    rows = _read([_failure(), _failure()], [_failure()])
    assert [r["issued"] for r in rows] == [1, 2, 1, 2, 3, 3]
    assert not any("prior" in r for r in rows[:4])
    assert rows[4]["prior"] == [1, 2] and rows[4]["prior_state"] == "located"
    different = _read([_failure(), _failure(PARTIAL)], [_failure()])
    assert "prior" not in different[4]


@pytest.mark.parametrize(
    "middle",
    [query(FINAL, PORTS), query(".items[]|keys", []), query(GUARDED, err=BAD_IP), query(GUARDED, [])],
)
def test_newer_indeterminate_or_successful_read_blocks_stale_error(middle):
    last = _read([_failure()], [middle], [_failure()])[-2]
    assert last["stage"] == "draft" and "prior" not in last


@pytest.mark.parametrize(
    "expr",
    [
        GUARDED.replace(".ports[]", ".ports[]?"),
        BOTH,
        FINAL,
        ".items[]|keys",
        GUARDED.replace("p:[.ports[]", "p:[.ports[]?"),
    ],
)
def test_other_port_modes_do_not_receive_a_required_traversal_notice(expr):
    assert not _read([_failure(expr)])


def test_changed_scope_or_api_invalidates_the_witness():
    latest = _read([query(GUARDED, err=ITERATE, version="v1")], [_failure()])
    assert not any("prior" in r for r in latest)
    assert [r["issued"] for r in latest if r["stage"] == "reply"] == [2]
    other = GUARDED.replace(".items[]|", '.items[]|select(.metadata.name=="elsewhere")|')
    assert "prior" not in _read([_failure()], [_failure(other)])[-2]


def _selector(item, key, value, echo):
    result = item["result"]
    data = json.loads(result["data"])
    result["params"][key] = value
    data["scope"][key] = echo
    result["data"] = json.dumps(data)
    return item


@pytest.mark.parametrize("key", ["label_selector", "field_selector"])
@pytest.mark.parametrize("value,alternate", [(None, ""), ("", None)])
def test_empty_selector_spelling_cannot_skip_corrected_peer(key, value, alternate):
    def bind(item, middle=False):
        return _selector(item, key, alternate if middle else value, None)

    drafts = _read([bind(_failure())], [bind(query(FINAL, PORTS), True)], [bind(_failure())])
    assert "prior" not in drafts[-2]
    assert "prior" not in _read([bind(_failure())], [bind(_failure(), True)])[-2]
    ips = _record(
        [bind(query(IP, err=BAD_IP))], [bind(query(ADDRESS, OK), True)], [bind(query(IP, err=BAD_IP))]
    )
    assert decision_drift.locate(ips["messages"], compacted=False)["first"] == []


@pytest.mark.parametrize("other", [".items[]|keys", ".items[]|.metadata"])
def test_unsupported_same_scope_projection_shadows_an_older_address_error(other):
    ips = _record([query(IP, err=BAD_IP)], [query(other, [])], [query(IP, err=BAD_IP)])
    assert decision_drift.locate(ips["messages"], compacted=False)["first"] == []


@pytest.mark.parametrize(
    "selector", ["app in (foo)", "app notin (bar)", "app=foo", "app in (bar,)", "foo,app notin (bar)"]
)
def test_conflicting_or_unhandled_api_filter_cannot_become_a_witness(selector):
    def entry(expr, err):
        expr = expr.replace(".items[]", '.items[]|select(.metadata.labels["app"]=="bar")')
        return _selector(query(expr, err=err), "label_selector", selector, selector)

    assert _read([entry(GUARDED, ITERATE)]) == []
    ips = _record([entry(IP, BAD_IP)], [entry(IP, BAD_IP)])
    assert decision_drift.locate(ips["messages"], compacted=False)["first"] == []


def test_recent_new_proof_can_supersede_unknown_in_same_scope():
    drafts = _read([query(".items[]|keys", [])], [_failure()], [_failure()])
    assert drafts[-2]["prior"] == [2]
    assert drafts[-2]["prior_state"] == "located"
