"""Compare interventions on the exact same prefix and account for changed correct answers."""

from copy import deepcopy

import pytest
from test_business_timing_pairs_capture import manifest
from test_business_timing_shortcut import matched

from experiments.business import timing_coach as coach
from experiments.business import timing_drafts as drafts
from experiments.business import timing_pairs as pairs
from experiments.business import timing_pairs_capture as capture
from experiments.business import timing_repair as fix

KEY = "c" * 32


def cases():
    return {row["target"]: capture.bands(row["sample"]) for row in manifest().values()}


@pytest.mark.parametrize("target", pairs.HYPOTHESES)
@pytest.mark.parametrize("order", drafts.ORDERS)
def test_no_hidden_or_duplicate_requests(target, order):
    task = cases()[target]
    calls = []

    def query(name):
        assert name not in calls
        assert name != "residual" or {"client", "server"} <= set(calls)
        calls.append(name)
        return task[name]

    source = drafts.propose(KEY, task["initial"], query, order)
    snapshot = deepcopy(source)
    prefix = tuple(calls)
    same = fix.branch(KEY, source, query, "original")
    assert same.decision == source.proposal and not same.added
    for policy, (_, limit, strict) in fix.POLICIES.items():
        calls[:] = prefix
        answer = fix.branch(KEY, source, query, policy)
        assert tuple(calls[len(prefix) :]) == answer.added
        assert len(answer.added) <= limit
        assert snapshot == source
        if answer.ambiguous_submission:
            assert not strict and answer.decision == source.proposal and source.check.status == "premature"
        elif answer.decision is not None:
            assert answer.decision == target
        if policy == "advice_full":
            assert answer.decision == target
        if policy == "advice_once" and source.check.next_page:
            assert answer.added == (source.check.next_page,)


def test_incompatible_guess_is_not_retained_after_a_new_receipt():
    data = cases()["client_before+rpc_residual"]
    receipts = ((KEY, "initial", data["initial"]),)
    # A plausible initial guess becomes impossible, but the new observation
    # alone still cannot discriminate among three two-location alternatives.
    draft = drafts.Draft(receipts, "client_before", coach.review(KEY, receipts, "client_before"))
    assert draft.check.status == "premature"
    answer = fix.branch(KEY, draft, data.get, "client_once")
    assert answer.decision is None and not answer.ambiguous_submission
    assert answer.added == ("client",)
    assert fix.branch(KEY, draft, data.get, "advice_full").decision == "client_before+rpc_residual"


def test_ambiguous_keep_does_not_apply_when_signal_unknown():
    data = cases()["handler"]
    draft = drafts.propose(KEY, data["initial"], data.get, "client_first")
    data["client"]["rpc"] = "uncertain"
    answer = fix.branch(KEY, draft, data.get, "advice_twice")
    assert answer.decision is None and not answer.ambiguous_submission and answer.added == ("client",)


@pytest.mark.parametrize("equal", [True, False])
def test_same_budget_correctness_and_regression_counts(tmp_path, equal):
    run = tmp_path / "run"
    capture.export(matched() if equal else manifest(), run, matched=equal)
    d = fix.audit(run)
    for name, plans in d["plans"].items():
        first = name == "client_first"
        assert plans["original"]["outcomes"]["exact"] == 7
        assert plans["reuse"]["outcomes"]["exact"] == (9 if first else 11)
        assert plans["reuse"]["extra"] == plans["reuse_strict"]["extra"] == 0
        assert plans["reuse_strict"]["changes"]["exact_to_abstained"] == 3
        for key in ("client_once", "server_once", "advice_once"):
            assert plans[key]["extra"] == (16 if first else 14)
            assert plans[key]["outcomes"]["exact"] == (19 if first else 17)
        assert plans["advice_once_strict"]["changes"]["exact_to_abstained"] == (1 if first else 3)
        assert plans["advice_twice"]["outcomes"]["exact"] == 21
        assert plans["advice_full"]["extra"] == (22 if first else 24)
        assert plans["advice_full"]["outcomes"]["exact"] == 22
        assert plans["advice_full"]["ambiguous_submissions"] == 0
        counts = d["one_page_comparison"][name]
        assert counts["client_once"]["different_page"] == 0
        assert counts["server_once"]["advice_only"] == counts["server_once"]["fixed_only"] == 2
        assert counts["server_once"]["different_page"] == 6
        for plan in plans.values():
            assert sum(plan["pages"].values()) == plan["extra"]
            assert sum(plan["outcomes"].values()) == 22
            net = sum(n if k.endswith("_to_exact") else -n for k, n in plan["changes"].items())
            assert plan["outcomes"]["exact"] == 7 + net
