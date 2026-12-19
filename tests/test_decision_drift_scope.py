"""Verify cross-application observations while keeping the dispatch rules unchanged."""

import json

import drift_cases_actions as examples
import pytest
from test_decision_drift import _check, _requests
from test_log_filter_guard import CONFLICT

from triage import decision_drift as drift
from triage import log_filter_guard, query_preflight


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


@pytest.mark.parametrize("ns", [None, "", "*", "a" * 64, "a.b", "null"])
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


@pytest.mark.parametrize("ns", ["boutique", "payments", "data-1"])
def test_earliest_bad_address_is_independent_of_dispatch_policy(ns):
    h = examples._prefix([_slices(ns, bad=True)], [examples._pods()], [_slices(ns, named=True)])
    draft = _check(h[:3])
    assert not drift.first_verified(draft)
    view = _check(h)
    assert [(i["turn"], i["prior"]) for i in view["first"]] == [(3, [1])]
    assert (
        drift.first_verified(view)
        == drift.first_verified(_check(h[:5]))
        == [{"kind": "address_index", "issued": 1, "turn": 1, "verified_from": 2, "verified_by": "reply"}]
    )
    assert drift._completed_actions(h[:4], 1) == drift.first_verified(view)
    request = h[2]["tool_calls"][0]
    assert query_preflight.risk(request, 1, 1) == ("address_index" if ns == "boutique" else None)
    assert len(draft["address_checks"]) == 1
    assert ns not in json.dumps(view)


@pytest.mark.parametrize(
    "title,calls",
    [
        ("parallel_first_attempts_then_direct_read", [1, 2]),
        ("same_namespace_other_service", [1]),
        ("renamed_projection_after_image_lookup", [1]),
        ("mixed_batch_after_reversed_replies", [1]),
    ],
)
def test_first_batch_is_preserved_even_if_the_next_request_is_right(title, calls):
    h = next(m for name, m, _, _ in examples.cases() if name == title)
    view = _check(h)
    first = drift.first_verified(view)
    assert [(r["turn"], r["issued"], r["verified_from"], r["kind"]) for r in first] == [
        (1, n, 2, "address_index") for n in calls
    ]
    assert view["first_preview"] is None


@pytest.mark.parametrize("ns", [None, "", "*", "a" * 64, "a.b", "UPPER", "null"])
def test_invalid_or_ambiguous_namespace_cannot_create_an_orphan_address_receipt(ns):
    h = examples._prefix([_slices(ns, bad=True)], [examples._pods()])
    assert not _check(h).get("address_checks")
    assert not drift._completed_actions(h[:4], 1)


@pytest.mark.parametrize(
    "damage", ["version", "envelope", "property", "contradiction", "selector", "truncated"]
)
def test_different_application_still_needs_its_own_consistent_receipt(damage):
    probe = _slices(bad=True)
    _, args, data = probe
    if damage == "version":
        data["scope"]["api_version"] = "v1"
    elif damage == "envelope":
        data["scope"]["namespace"] = "unrelated"
    elif damage == "property":
        data["stderr"] = examples._BAD_IP.replace('"ip"', '"missing"')
    elif damage in ("selector", "contradiction"):
        selector = "app<>db" if damage == "selector" else "app=api,app=db"
        args["label_selector"] = data["scope"]["label_selector"] = selector
    h = examples._prefix([probe], [examples._pods()])
    if damage == "truncated":
        h[3]["content"] = "truncated"
    view = _check(h)
    assert not drift.first_verified(view)
    assert not drift._completed_actions(h[:4], 1)
    assert not any(r["stage"] == "reply" for r in view.get("address_checks", ()))


@pytest.mark.parametrize("reverse", [True, False])
def test_corrected_address_read_keeps_both_original_receipts_in_a_different_namespace(reverse):
    from test_drift_verified_prompt import _boundaries, _tails

    h = examples._prefix(
        [_slices(bad=True), _slices(bad=True, named=True)], [examples._slices(examples._DIRECT)]
    )
    if not reverse:
        h[3:5] = reversed(h[3:5])
    actor, rows, copy = next(_boundaries(h))
    assert not actor.first_verified
    first = actor.first_verified_after_replies(rows, compacted=False)["first_verified"]
    assert [(r["turn"], r["issued"], r["verified_by"]) for r in first] == [(1, 1, "reply"), (1, 2, "reply")]
    issues = []
    for receipt, text in enumerate(_tails(rows, copy), 1):
        pos = 3 - receipt if reverse else receipt
        assert f"第 1 轮发出 #{pos}" in text and ".ip" in text
        assert "payments" not in text and "ledger" not in text
        issues.append({"position": pos, "receipt": receipt, "kind": "address_index"})
    review = actor.begin_self_review(rows, compacted=False, sent=None, with_receipts=True)
    assert sorted(review(json.dumps({"issues": issues}))["paired_matches"]) == [1, 2]
