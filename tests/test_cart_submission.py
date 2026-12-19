"""Independent RPC, quantity and cache checks for a serial 'readded' submission."""

import json
from copy import deepcopy
from dataclasses import replace

import pytest
from test_cart_evidence import batch, sample

from experiments.business import cart_submission as lab
from triage import cart_submission as guard
from triage import timeline_review


def _make(case="ACDEB"):
    joined = lab.capture(sample(case))
    return joined.incident, (joined.counts(), joined.versions())


def _result(episode, counts=None, versions=None):
    snapshot = deepcopy((episode, counts, versions))
    ans = guard.pending(*episode, counts=counts, versions=versions)
    assert ans["original"] == timeline_review.pending(*episode)
    assert snapshot == (episode, counts, versions)
    assert all(k not in json.dumps(ans) for k in (episode[0]["session"], episode[2].get("paid") or "private"))
    return ans["readd"]


@pytest.mark.parametrize(
    "case,delta,mechanism",
    [
        ("ACDEB", 2, "stale_add_write"),
        ("CADEB", 2, "stale_add_write"),
        ("CDEAB", 0, "added_to_empty_cart"),
        ("CDAEB", 0, "added_to_empty_cart"),
        ("larger", 0, "added_to_empty_cart"),
        ("serial", 0, "added_to_empty_cart"),
    ],
)
def test_legacy_agrees_for_the_same_return_sequence_but_the_evidence_differs(case, delta, mechanism):
    episode, (c, v) = _make(case)
    assert episode[2]["mechanism"] == "readded"
    assert _result(episode) == {"step": 5, "state": "unconfirmed", "next_check": "quantities"}
    partial = _result(episode, c)
    assert partial["balance"] == delta and "mechanism" not in partial
    assert partial["state"] == ("contradicted" if delta else "unconfirmed")
    full = _result(episode, c, v)
    assert full["mechanism"] == mechanism and full["state"] == ("contradicted" if delta else "confirmed")
    assert full["cache_events"] == list(range(5, 11)) and full["next_check"] is None
    assert _result(episode, None, v) == _result(episode)


def test_same_public_history_interchange_changes_only_identity_and_must_not_join():
    a, (ca, va) = _make("ACDEB")
    b, (cb, vb) = _make("CDEAB")
    for episode, counts, versions, other in [(a, ca, va, vb), (b, cb, vb, va)]:
        assert _result(episode, cb if counts is ca else ca, other)["next_check"] == "scope"
        bad = _result(episode, counts, other)
        assert bad["next_check"] == "verify_cache_scope" and "mechanism" not in bad
        assert bad["balance"] == _result(episode, counts, versions)["balance"]


@pytest.mark.parametrize(
    "field,other",
    [
        ("session", "a" * 24),
        ("order", "b" * 24),
        ("cutoff", 11),
        ("cutoff", 10.0),
        ("add", "c" * 24),
        ("final", "d" * 24),
    ],
)
def test_a_matching_count_or_cache_cannot_substitute_for_original_link(field, other):
    ep, (c, v) = _make()
    link = replace(c.link, **{field: other})
    assert _result(ep, replace(c, link=link), v)["next_check"] == "scope"
    assert _result(ep, c, replace(v, link=link))["next_check"] == "verify_cache_scope"


@pytest.mark.parametrize(
    "change",
    [
        {"complete": 1},
        {"middle": False},
        {"paid": True},
        {"paid": 0},
        {"initial": 0},
        {"added": 0},
        {"middle": 1},
        {"final": 0},
    ],
)
def test_counts_require_full_coverage_and_consistency_with_both_readbacks(change):
    ep, (c, v) = _make()
    result = _result(ep, replace(c, **change), v)
    assert result["state"] == "unconfirmed" and "balance" not in result


@pytest.mark.parametrize("damage", ["missing", "version", "reverse", "incomplete", "map"])
def test_broken_versions_do_not_destroy_the_count_witness(damage):
    ep, (c, v) = _make()
    if damage == "missing":
        v.rows.pop()
    elif damage == "version":
        v.rows[4]["version"] += 1
    elif damage == "reverse":
        v.rows.reverse()
    elif damage == "incomplete":
        v = replace(v, complete=1)
    else:
        v = replace(v, rows={})
    ans = _result(ep, c, v)
    assert ans == {**_result(ep, c), "next_check": "verify_cache_scope"}


@pytest.mark.parametrize("damage", ["repeat_id", "wrong_seed", "clock", "bad_status", "unlinked_time"])
def test_malformed_early_witness_cannot_confirm_normal_readdition(damage):
    (task, h, req), (c, v) = _make("CDEAB")
    events = h[1]["reply"]["matches"][0]["events"]
    if damage == "repeat_id":
        events[0]["id"] = events[1]["id"]
    elif damage == "wrong_seed":
        events[0]["lines"] = 1
    elif damage == "clock":
        events[0]["tick"] = True
    elif damage == "bad_status":
        events[1]["status"] = "FailedPrecondition"
    else:
        h[1]["reply"]["matches"][0]["since"] = 3
    assert _result((task, h, req), c, v)["next_check"] == "scope"


def test_no_new_claim_before_submission_or_on_ambiguous_or_different_submission():
    (task, h, req), (c, v) = _make()
    for i in range(4):
        assert set(guard.pending(task, h[:i], h[i]["request"], counts=c, versions=v)) == {"original"}
    req["latest"] = "f" * 24
    assert guard.pending(task, h, req) == {"original": timeline_review.pending(task, h, req)}
    for mode in ("ABCDE", "CABDE", "ACDBE"):
        episode = lab.capture(sample(mode)).incident
        assert set(guard.pending(*episode, counts=c, versions=v)) == {"original"}


def test_coverage_retains_the_18_unassessed_rows_in_both_orders():
    rows = batch()["samples"]
    expected = {
        "all": 36,
        "eligible": 18,
        "rpc_unconfirmed": 18,
        "legacy_balanced": 12,
        "legacy_excess": 6,
        "counts_contradicted": 6,
        "counts_unconfirmed": 12,
        "versions_confirmed": 12,
        "versions_contradicted": 6,
        "outside_balanced": 6,
        "outside_missing": 6,
        "outside_excess": 6,
        "checked_added_to_empty_cart": 12,
        "checked_stale_add_write": 6,
    }
    assert lab.compare(rows) == lab.compare(rows[::-1]) == expected


@pytest.mark.parametrize(
    "action,field",
    [
        ("ledger", "session"),
        ("activity", "session"),
        ("trace", "session"),
        ("trace", "request"),
        ("read", "request"),
        ("add", "session"),
    ],
)
def test_mismatched_witness_scope_cannot_clear_a_readd(action, field):
    ep, (c, v) = _make("CDEAB")
    _, h, _ = ep
    turns = {x["request"]["op"]: x["reply"]["matches"] for x in h}
    if action == "add":
        turns["activity"][0]["events"][4][field] = "e" * 24
    elif action == "trace":
        turns["trace"][1][field] = "e" * 24
    elif action == "read":
        turns["trace"][0]["request"] = "e" * 24
    else:
        turns[action][0][field] = "e" * 24
    assert _result(ep, c, v) == {"step": 5, "state": "unconfirmed", "next_check": "scope"}


def test_balanced_total_but_different_split_cannot_verify_a_fresh_add():
    ep, (c, v) = _make("CDEAB")
    verdict = _result(ep, replace(c, paid=1, final=2), v)
    assert verdict["balance"] == 0 and verdict["state"] == "contradicted"
    assert verdict["effect"] == "unexpected_split" and "mechanism" not in verdict


def test_public_k_pair_has_the_same_initial_decision_and_different_version_evidence():
    a, b = lab.example()
    assert a["original"] == b["original"] == "readded" and a["rpc"] == b["rpc"]
    assert a["counts"]["balance"] == 2 and b["counts"]["balance"] == 0
    assert a["versions"]["mechanism"] == "stale_add_write"
    assert b["versions"]["mechanism"] == "added_to_empty_cart"
    assert "mechanism" not in a["counts"] and "mechanism" not in b["counts"]


@pytest.mark.parametrize("case", ["ACDEB", "CDEAB"])
@pytest.mark.parametrize("change", ["seed", "error", "incomplete", "report", "mixed", "envelope", "unlink"])
def test_altered_witness_cannot_inherit_receipts(case, change):
    ep, (c, v) = _make(case)
    task, h, req = ep
    reply = h[1]["reply"]
    activity = reply["matches"][0]
    if change == "seed":
        activity["events"][1]["id"] = "a" * 24
    elif change == "error":
        reply["error"] = "partial"
    elif change == "incomplete":
        activity["complete"] = False
    elif change == "report":
        activity["since"] = 0
    elif change == "mixed":
        activity["events"][0]["error"] = "partial"
    elif change == "envelope":
        h[0]["reply"]["matches"] = tuple(h[0]["reply"]["matches"])
    else:
        c = replace(c, link=replace(c.link, witnesses=()))
    assert timeline_review.pending(task, h, req)["state"] == "clear"
    assert _result(ep, c, v) == {"step": 5, "state": "unconfirmed", "next_check": "scope"}


@pytest.mark.parametrize("where", range(4))
def test_activity_query_order_does_not_affect_the_link(where):
    ep, (c, v) = _make()
    task, h, _ = ep
    ans = _result(ep, c, v)
    h.insert(where, h.pop(1))
    assert guard.bind(task, h) == c.link
    assert _result(ep, c, v) == ans


def test_same_capture_offset_cannot_share_session_or_order_across_batches():
    a, (ca, va) = _make("ACDEB")
    b, (cb, vb) = _make("CDEAB")
    assert ca.link.witnesses == cb.link.witnesses
    assert ca.link.session != cb.link.session and ca.link.order != cb.link.order
    for ep, c, v in ((a, cb, vb), (b, ca, va)):
        assert _result(ep, c, v) == {"step": 5, "state": "unconfirmed", "next_check": "scope"}
