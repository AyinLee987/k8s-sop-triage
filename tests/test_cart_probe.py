"""Cache-read budgets and paired evidence. No call to live tools."""

from dataclasses import replace

import pytest
from test_cart_commit import fixture
from test_cart_evidence import sample

from experiments.business import cart_probe, cart_submission
from triage import cart_submission as check


@pytest.mark.parametrize(
    "case,expected",
    [
        ("CDEAB", ("claims", "all")),
        ("ABCDE", ("all",)),
        ("CABDE", ("anomalies", "claims", "all")),
        ("ACDEB", ("anomalies", "claims", "all")),
        ("CADBE", ("anomalies", "claims", "all")),
    ],
)
def test_count_real_read_requests_and_refuse_to_guess_on_missing_version(case, expected):
    view = cart_submission.capture(sample(case))
    fetched = []

    class Reader:
        incident = view.incident

        def counts(self):
            return view.counts()

        def versions(self):
            fetched.append(case)

    for policy in cart_probe.POLICIES:
        fetched.clear()
        p = cart_probe.plan(Reader(), policy)
        assert p.read_versions is (policy in expected)
        assert fetched == ([case] if policy in expected else [])
        assert not p.mechanism and not p.confirms_readd
        if policy != "sign":
            assert not p.candidate


@pytest.mark.parametrize("mode", ["anomalies", "claims", "all"])
def test_never_fetch_on_invalid_or_missing_counts_or_unrelated_submission(mode):
    view = cart_submission.capture(sample("ACDEB"))
    mismatch = cart_submission.capture(sample("CDEAB"))
    for c in (None, mismatch.counts(), replace(view.counts(), complete=False)):
        assert not check.needs_versions(*view.incident, counts=c, coverage=mode)
    task, h, req = view.incident
    assert not check.needs_versions(task, h, {**req, "events": []}, counts=view.counts(), coverage=mode)
    assert not check.needs_versions(task, h[:1], h[1]["request"], counts=view.counts(), coverage=mode)


def test_balance_zero_alone_is_not_a_safe_reason_to_skip_evidence():
    view = cart_submission.capture(sample("CDEAB"))
    assert not check.needs_versions(*view.incident, counts=view.counts())
    suspect = replace(view.counts(), paid=1, final=2)
    assert check.needs_versions(*view.incident, counts=suspect)
    with pytest.raises(ValueError, match="coverage"):
        check.needs_versions(*view.incident, counts=suspect, coverage="ALL")


def test_counts_and_version_order_can_disagree_and_sign_cannot_establish_a_cause():
    row = sample("CDEAB")
    row["pages"][-1] = 3
    view = cart_submission.capture(row)
    sign = cart_probe.plan(view, "sign")
    assert sign.candidate == "add" and not sign.mechanism
    guarded = cart_probe.plan(view, "anomalies")
    assert guarded.effect == "excess" and guarded.read_versions
    assert not guarded.mechanism and not guarded.candidate


def test_four_policies_share_decisions_but_not_explanations():
    trials = fixture()["trials"]
    first = cart_probe.compare(trials)
    for arm in ("add", "subtract"):
        trials[arm]["samples"].reverse()
    assert first == cart_probe.compare(trials)
    for key, bundles, explained, balanced, confirms in [
        ("sign", 0, 0, 0, 0),
        ("anomalies", 18, 18, 0, 0),
        ("claims", 30, 18, 12, 12),
        ("all", 36, 18, 18, 12),
    ]:
        assert first[key] == {
            "orders": 36,
            "imbalance_explained": explained,
            "balanced_explained": balanced,
            "confirmed_readds": confirms,
            "version_bundles": bundles,
            "detected": 18,
            "imbalanced": 18,
            "unique_match": 18,
            "candidates_on_balanced": 0,
            "no_unique_single_change": 0,
            "unselected": 0,
        }


@pytest.mark.parametrize("target", ["add", "subtract"])
def test_independent_scorer_cannot_count_both_or_neither_as_unique(target):
    trials = fixture()["trials"]
    # Test the scorer separately from the pinned source validator. Alter the
    # observed results of one intervention without changing any input view.
    row = next(x for x in trials[target]["samples"] if x["case"] == "CABDE")
    row["pages"][-1] = row["http"]["added"][1] if target == "add" else 0
    totals = cart_probe.compare(trials)
    assert all(t["unique_match"] == 17 and t["no_unique_single_change"] == 1 for t in totals.values())
