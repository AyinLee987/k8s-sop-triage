"""A valid evidence gap can be investigated without calling it an agent error."""

import json
from copy import deepcopy
from dataclasses import replace

import pytest
from test_cart_evidence import batch, sample

from experiments.business import cart_submission as lab
from triage import cart_submission, timeline_review


def _ask(episode, counts=None, versions=None):
    saved = deepcopy((episode, counts, versions))
    decision = cart_submission.pending(*episode, counts=counts, versions=versions, follow_abstentions=True)
    assert decision["original"] == timeline_review.pending(*episode)
    assert saved == (episode, counts, versions)
    assert episode[0]["session"] not in json.dumps(decision)
    assert episode[2]["paid"] not in json.dumps(decision)
    assert decision["original"] == {"step": None, "state": "clear", "issue": None}
    extra = decision["followup"]
    assert "step" not in extra and extra["submission_step"] == 5
    return extra


@pytest.mark.parametrize(
    "case,effect,change,why",
    [
        ("ABCDE", "balanced", 0, "included_in_order"),
        ("ACBDE", "missing", -1, "cleared_after_order_read"),
        ("CABDE", "missing", -1, "cleared_after_order_read"),
        ("ACDBE", "excess", 2, "stale_add_write"),
        ("CADBE", "excess", 2, "stale_add_write"),
        ("CDABE", "balanced", 0, "added_to_empty_cart"),
    ],
)
def test_only_version_witness_can_explain_the_effect(case, effect, change, why):
    joined = lab.capture(sample(case))
    inc, c, v = joined.incident, joined.counts(), joined.versions()
    assert inc[2]["mechanism"] == "insufficient_evidence"
    assert c.link.add not in inc[2]["events"]
    assert (
        _ask(inc)
        == _ask(inc, None, v)
        == {"submission_step": 5, "state": "unconfirmed", "next_check": "quantities"}
    )
    partial = _ask(inc, c)
    assert partial == {
        "submission_step": 5,
        "state": "counts_only",
        "effect": effect,
        "balance": change,
        "next_check": "cache_versions",
    }
    assert _ask(inc, c, v) == {
        **partial,
        "state": "explained",
        "mechanism": why,
        "cache_events": list(range(5, 11)),
        "next_check": None,
    }
    for switch in (False, None, 1, "true"):
        assert set(cart_submission.pending(*inc, counts=c, versions=v, follow_abstentions=switch)) == {
            "original"
        }


@pytest.mark.parametrize("case,other", [("ABCDE", "CABDE"), ("ACDBE", "CDABE")])
def test_same_shape_receipts_cannot_replace_one_another(case, other):
    x, y = lab.capture(sample(case)), lab.capture(sample(other))
    inc = x.incident
    assert _ask(inc, y.counts(), y.versions())["next_check"] == "scope"
    expected = {**_ask(inc, x.counts()), "next_check": "verify_cache_scope"}
    for v in (
        y.versions(),
        replace(x.versions(), complete=False),
        replace(x.versions(), rows=y.versions().rows),
    ):
        assert _ask(inc, x.counts(), v) == expected
    v = x.versions()
    v.rows[4]["version"] += 1
    assert _ask(inc, x.counts(), v) == expected


@pytest.mark.parametrize("case", ["ACBDE", "CADBE"])
@pytest.mark.parametrize("field", ["middle", "final"])
@pytest.mark.parametrize("value", [None, False, -1, 1_000_001, "flip"])
def test_both_readbacks_must_match_line_presence(case, field, value):
    joined = lab.capture(sample(case))
    c = joined.counts()
    if value == "flip":
        value = int(not getattr(c, field))
    bad = replace(c, **{field: value})
    assert _ask(joined.incident, bad, joined.versions()) == {
        "submission_step": 5,
        "state": "unconfirmed",
        "next_check": "verify_counts",
    }


@pytest.mark.parametrize("middle,last", [(2, 1), (1, 0), (1, 2), (True, 1), (0, False)])
def test_unrecognized_cart_profiles_cannot_request_quantities(middle, last):
    joined = lab.capture(sample("ACDBE"))
    ep = joined.incident
    events = ep[1][1]["reply"]["matches"][0]["events"]
    events[3]["lines"] = middle
    events[5]["lines"] = last
    assert cart_submission.bind(*ep[:2]) is None
    ans = cart_submission.pending(
        *ep, follow_abstentions=True, counts=joined.counts(), versions=joined.versions()
    )
    assert ans.get("followup", {}).get("next_check", "scope") == "scope"
    assert "readd" not in ans


def test_never_promote_reviewer_abstention_flag_or_query_prefix_to_followup():
    joined = lab.capture(sample("ACBDE"))
    task, h, req = joined.incident
    for i in range(4):
        assert set(cart_submission.pending(task, h[:i], h[i]["request"], follow_abstentions=True)) == {
            "original"
        }
    for stmt in ({**req, "events": []}, {**req, "paid": "1" * 24}):
        res = cart_submission.pending(task, h, stmt, follow_abstentions=True)
        assert set(res) == {"original"} and res["original"]["state"] == "flag"
    h[1]["reply"]["matches"] = []
    res = cart_submission.pending(task, h, req, follow_abstentions=True)
    assert set(res) == {"original"} and res["original"]["state"] == "abstain"


def test_public_pairs_have_indistinguishable_readbacks_but_opposite_quantity_findings():
    included, missing, fresh, excess = lab.example(followup=True)
    assert included["rpc"] == missing["rpc"] == fresh["rpc"] == excess["rpc"]
    assert [x["counts"]["balance"] for x in (included, missing, fresh, excess)] == [0, -2, 0, 4]
    assert all(x["original"] == "insufficient_evidence" for x in (included, missing, fresh, excess))


def test_disjoint_frozen_selection_and_independent_ledger_imbalance():
    samples = batch()["samples"]
    first = lab.compare(samples)
    second = lab.compare(samples, followup=True)
    assert second == lab.compare(samples[::-1], followup=True)
    assert first["eligible"] + second["eligible"] == len(samples) == 36
    assert second["eligible"] == second["rpc_unconfirmed"] == second["versions_explained"] == 18
    for outcome in ("missing", "excess", "balanced"):
        assert second["counts_" + outcome] == first["outside_" + outcome] == 6
    assert second["units_missing"] == 10 and second["units_excess"] == 14
    assert second["checked_cleared_after_order_read"] == second["checked_stale_add_write"] == 6
    assert second["checked_added_to_empty_cart"] == second["checked_included_in_order"] == 3
