"""Verify cross-application observations while keeping the dispatch rules unchanged."""

import json

import drift_cases_actions as examples
import pytest
from test_decision_drift import _check, _requests
from test_log_filter_guard import CONFLICT

from triage import decision_drift as drift
from triage import log_filter_guard


def _slices(ns="payments", *, service="ledger", named=False, bad=False):
    expr = examples._NAMED if named else examples._PATH
    entry = examples._slices(expr, service, error=examples._BAD_IP if bad else None)
    entry[1]["namespace"] = entry[2]["scope"]["namespace"] = ns
    return entry


@pytest.mark.parametrize(("name", "messages", "expected", "why"), list(examples.cases()))
def test_other_workload(name, messages, expected, why):
    info = _check(messages)
    assert [(r["turn"], r["issued"], r["kind"]) for r in info["first"]] == expected, (name, why)
    assert info["first_preview"] is None
    assert "payments" not in json.dumps(info)


@pytest.mark.parametrize("ns", ["boutique", "payments", "billing-2"])
@pytest.mark.parametrize("pod", [CONFLICT["pod_name"], "ledger-0", "db.one"])
def test_only_domain_changes(ns, pod):
    args = {**CONFLICT, "namespace": ns, "pod_name": pod}
    (event,) = _check([_requests(("one", args))])["first"]
    assert event["kind"] == "empty_by_construction"
    if args != CONFLICT:
        assert log_filter_guard.classify(args) == "unsupported"


@pytest.mark.parametrize(
    "change",
    [
        {"namespace": "A"},
        {"namespace": None},
        {"namespace": "x.y"},
        {"namespace": "a" * 64},
        {"namespace": "all/*"},
        {"pod_name": ".pod"},
        {"pod_name": "x..y"},
        {"pod_name": "bad/pod"},
        {"limit": True},
        {"start_time": "-bad"},
        {"exclude_filter": "private.*"},
        {"exclude_filter": "retry"},
        {"filter": "x\ny"},
        {"filter": "x|"},
        {"another": "value"},
    ],
)
def test_refuse_unverified_filters(change):
    params = {**CONFLICT, "namespace": "payments", "pod_name": "ledger-0", **change}
    assert not _check([_requests(("one", params))])["first"]


@pytest.mark.parametrize("ns", ["boutique", "payments", "data-1"])
def test_proof_is_bound_to_both_requests(ns):
    probe = _slices(ns, bad=True)
    ok = examples._prefix([probe], [_slices(ns, named=True)])
    assert _check(ok)["first"][0]["prior"] == [1]
    for later in (_slices("sandbox"), _slices(ns, service="settler")):
        assert not _check(examples._prefix([probe], [later]))["events"]
    ok[3]["content"] = ok[3]["content"].replace('"ledger"', '"other"').replace("name=ledger", "name=other")
    assert not _check(ok)["events"]


@pytest.mark.parametrize("ns", [None, "", "*", "a" * 64, "a.b"])
def test_no_repeat_for_unspecified_or_invalid_namespace(ns):
    assert not _check(examples._prefix([_slices(ns, bad=True)], [_slices(ns)]))["events"]


def test_mixed_evidence_cannot_promote_an_earlier_error():
    bad = _slices(bad=True)
    same = examples._prefix([bad, bad], [_slices()])
    assert _check(same)["first"][0]["prior"] == [1, 2]
    same[3]["content"] = "truncated"
    assert not _check(same)["events"]
    same[3], same[4] = same[4], same[3]
    assert not _check(same)["events"]
    later = examples._prefix([bad], [_slices()], [_slices()])
    later[-2]["content"] = "truncated"
    # The middle request was already a repeat when it was issued. Its
    # truncated receipt must not be skipped to blame the third request.
    assert [event["issued"] for event in _check(later)["events"]] == [2]


@pytest.mark.parametrize(
    "meta",
    [
        {"provider_specific_fields": {"refusal": "private"}},
        {"token_count": -1},
        {"content": []},
        {"other": "private"},
    ],
)
def test_prior_boundary_must_match_incremental_and_replay(meta):
    history = examples._prefix([_slices(bad=True)], [_slices()])
    history[2].update(meta)
    for check in (drift.pending, drift.locate):
        assert check(history, compacted=False) is None
