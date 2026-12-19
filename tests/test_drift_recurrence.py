"""Adversarial controls for the issue-level recurrence denominator."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import replace

import pytest
from test_decision_log_time import _END, _START, _time
from test_endpoint_query import ADDRESS, BAD_IP, IP, query
from test_table_columns import _APP, _IMAGE_ERROR, _NAME, _PORT, _SECOND, _table
from test_tool_localization_query import _raw

from scripts import drift_recurrence as repeat
from triage import decision_drift


def _check(*batches):
    h = _raw(*batches)["messages"]
    before = deepcopy(h)
    data = repeat.audit(h)
    assert h == before and all(
        x not in json.dumps(data) for x in ("private", "boutique", "metadata.name", "containers[1]")
    )
    return data


def _container(fail):
    return _table(
        "deployments", _NAME + "," + _SECOND, error=_IMAGE_ERROR if fail else None, count=0 if fail else 1
    )


def test_original_bad_index_can_become_valid_only_the_next_reply_distinguishes_it():
    bad = _raw([_container(True)], [_container(True)])["messages"]
    ok = _raw([_container(True)], [_container(False)])["messages"]
    assert ok[:-2] == bad[:-2]
    draft = decision_drift.pending(ok[:-2], compacted=False)
    assert draft == decision_drift.pending(bad[:-2], compacted=False)
    assert not any(a["turn"] == 2 for a in decision_drift.verified_actions(draft))
    before = repeat.audit(ok)
    after = repeat.audit(bad)
    assert before["repeated_requests"] == after["repeated_requests"] == 1
    assert before["same_field"] == 0 and after["same_field_reply"] == 1
    assert after["same_field_draft"] == 0 and after["field_prior_reply"] == 1


def test_parallel_siblings_are_not_predecessors_and_reversing_arrivals_does_not_change_counts():
    h = _raw([_time(), _time()], [_time()])["messages"]
    pair = repeat.audit([*h[:5], h[-1]])
    assert pair["actions"] == pair["same_field_parallel_peer"] == 2
    assert pair["same_field"] == pair["repeated_requests"] == 0
    result = repeat.audit(h)
    assert result["first_actions_revisited"] == 2
    assert result["same_field"] == result["same_field_next"] == result["same_request"] == 1
    h[3:5] = reversed(h[3:5])
    assert repeat.audit(h) == result


def test_separate_same_type_different_fields_and_same_field_different_pod():
    fields = _check([_time()], [_time(_START)])
    assert fields["same_family"] == fields["family_without_field_match"] == 1 and not fields["same_field"]
    other = _check([_time()], [_time({**_END, "pod_name": "frontend-x"})])
    assert other["same_field"] == other["field_scope_changed"] == other["field_but_changed_request"] == 1
    assert not other["same_field_and_scope"]
    limit = _check([_time()], [_time({**_END, "limit": 65})])
    assert limit["same_field_and_scope"] == 1 and not limit["same_request"]


def test_not_just_latest_request_and_no_backfill_of_delayed_visibility():
    h = _raw([_time()], [_time(_START)], [_time()])["messages"]
    facts, duplicates = repeat._freeze(h)
    assert duplicates == {3} and "shippingservice" not in repr(facts)
    assert repeat._links(facts[-1], facts)["same_field"] == {1}
    assert not repeat._links(facts[-1], [replace(facts[0], visible=4)])
    r = repeat.audit(h)
    assert r["same_field"] == 1 and not r["field_previous_issue_batch"] and not r["same_field_next"]
    assert r["same_family"] == 2 and r["same_family_from_first"] == 2


def test_repeated_address_defect_is_linked_to_reply_even_after_an_unrelated_call():
    r = _check([query(IP, err=BAD_IP)], [_table("services", _NAME, count=1)], [query(IP, err=BAD_IP)])
    assert r["same_field_reason_address_index"] == r["same_field_draft"] == r["field_prior_reply"] == 1
    assert r["field_after_unflagged_batch"] == 1 and not r["same_field_next"]
    # Intervening comparable evidence changes whether the original
    # diagnostic still supports a pre-dispatch warning. Do not backdate it.
    changed = _check([query(IP, err=BAD_IP)], [query(ADDRESS)], [query(IP, err=BAD_IP)])
    assert changed["same_field_reply"] == 1 and not changed["same_field_draft"]
    good = _check([query(ADDRESS)], [query(ADDRESS)])
    assert good["repeated_requests"] == 1 and not good["actions"]


def test_metadata_requires_full_path_not_ordinal_or_header_alias():
    def meta(key, before=""):
        return _table("endpointslices", before + "KEY:.metadata.labels.kubernetes.io/" + key, count=1)

    a = meta("service-name")
    assert _check([a], [meta("service-name", _NAME + ",")])["same_field"] == 1
    assert _check([a], [meta("other")])["same_family"] == 1
    assert _check([a], [meta("other")])["same_field"] == 0


def test_multiple_defects_and_json_key_order_cannot_double_count_or_hide_a_repeat():
    v = _table("services", _PORT + "," + _APP)
    item = _table("services", _APP + "," + _NAME)
    assert _check([v], [item])["same_field"] == 1
    later = deepcopy(v)
    later["result"]["params"] = dict(reversed(later["result"]["params"].items()))
    result = _check([v], [later])
    assert result["same_field"] == result["repeated_requests"] == 1
    reverse = repeat._key({"name": "q", "arguments": '{"count":1,"a":2}'})
    assert reverse == repeat._key({"name": "q", "arguments": '{"a":2,"count":1}'})
    assert reverse != repeat._key({"name": "q", "arguments": '{"a":2,"count":true}'})


def test_syntax_problem_without_a_located_key_cannot_match_fields_or_establish_a_scope():
    problem = {
        "kind": "invalid_arguments",
        "turn": 1,
        "verified_from": 1,
        "issued": 1,
        "verified_by": "draft",
    }
    fn = {"name": "fetch_pod_logs", "arguments": '{"namespace":"boutique","filter":'}
    a = repeat._finding(problem, fn)
    assert not a.fields and a.scope is None
    later = replace(a, issued=2, turn=2)
    assert repeat._relations(later, a) == {
        "same_request": True,
        "same_family": True,
        "same_field": False,
        "same_field_and_scope": False,
    }
    b = repeat._finding({**problem, "field": "filter", "problem": "missing_value"}, fn)
    assert b.scope is None and b.fields
    assert not repeat._relations(b, b)["same_field_and_scope"]


def test_require_complete_per_investigation_history():
    h = _raw([_time()])["messages"]
    with pytest.raises(ValueError):
        repeat.audit(h[:-1])
    with pytest.raises(ValueError):
        repeat.audit(h[:-2] + [h[-1]])
