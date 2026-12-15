"""Distinguish a successful follow-up from a change in the mix of page visits."""

import pytest
from test_observation_regression import complete, observe, pages
from test_reflect_trials import record

from scripts import holmes_loop as loop
from triage import (
    current_witness,
    observation_stats,
    population_ranks,
    remediate,
    repair_evidence,
    sample_match,
    symptom_scope,
    traffic_scope,
)


def sample(status, *, path="/cart", method="GET", slow=0):
    response = complete("tested", status, path=path)
    if method:
        response["http.req.method"] = method
    else:
        del response["http.req.method"]
    stats = observe([*pages(27, slow=slow), complete("a"), complete("b"), response])
    return dict(stats, seconds=75)


def user(summary):
    return {"messages": [{"role": "user", "content": symptom_scope.MARKER + summary}]}


def previous(stats, *, resolved):
    return dict(
        {k: v for k, v in stats.items() if "_get_" not in k and k != "seconds_basis"},
        observation_revision="frontend-v4",
        summary_revision="http-v2",
        resolved=resolved,
    )


def test_identical_prior_aggregates_must_not_be_reinterpreted():
    refused, elsewhere = sample(403), sample(404, path="/not-found")
    assert not refused["resolved"] and elsewhere["resolved"]
    old = previous(refused, resolved=True)
    assert old == previous(elsewhere, resolved=True)
    assert remediate.consistent_observation(old)
    assert not remediate.consistent_observation(dict(old, resolved=False))
    assert "4xx" not in remediate.describe(old)
    assert sample_match._measurement({**user(remediate.describe(old)), "before": old}) == old
    failed = previous(sample(503), resolved=False)
    assert remediate.improved(failed, old)
    assert not remediate.improved(failed, elsewhere)
    assert not remediate.improved(refused, old)


@pytest.mark.parametrize(
    "changes",
    [
        {"home_get_4xx": 1},
        {"home_get_5xx": 1},
        {"cart_get_2xx": 1},
        {"cart_get_4xx": -1},
        {"cart_get_4xx": True},
        {"home_get_2xx": 27.0},
        {"summary_revision": "http-v2"},
        {"observation_revision": "frontend-v4"},
        {"observation_revision": "frontend-v4", "summary_revision": "http-v2"},
        {"resolved": True},
    ],
)
def test_route_counts_have_exact_types_and_cannot_exceed_global_capacity(changes):
    stats = sample(403)
    assert remediate.reliable_observation(stats)
    assert not remediate.consistent_observation(stats | changes)


def test_missing_method_cannot_establish_page_success_or_refusal():
    unknown = sample(403, method=None)
    assert unknown["other_4xx"] == 1 and unknown["cart_get_4xx"] == 0
    assert not remediate.improved(sample(500), sample(200, method=None))


def test_positive_page_counts_round_trip_and_bind_to_the_correct_route():
    stats = sample(403)
    assert stats["observation_revision"] == traffic_scope.OBSERVATION_REVISION
    message = remediate.describe(stats, checkout=True)
    assert "GET / 返回 4xx 共 0 次，GET /cart 返回 4xx 共 1 次。" in message
    public = user(message)
    metrics = symptom_scope.monitor(public)
    assert metrics["page_4xx"] == 1 and metrics["failed"] == metrics["http_5xx"] == 0
    ranks = population_ranks.read(public)
    assert current_witness.solve(metrics, ranks)
    assert not current_witness.solve(metrics | {"page_4xx": 29}, ranks)
    assert sample_match._measurement({**public, "observed": stats}) == stats
    assert not sample_match._measurement({**public, "observed": sample(403, path="/")})
    assert not sample_match._measurement({**user(message.split("浏览页面时")[0]), "observed": stats})
    for text in ("0", "01", "29", "-1"):
        assert not symptom_scope.monitor(
            user(message.replace("/cart 返回 4xx 共 1", f"/cart 返回 4xx 共 {text}"))
        )


def test_transferring_a_failure_can_keep_the_total_fixed_as_latency_improves():
    shared = [*pages(26), complete("one"), complete("two")]
    before = observe(
        [*pages(26, slow=12), *shared[-2:], complete("u", 500, path="/"), complete("v", path="/cart")]
    )
    for path in ("/cart", "/product/ABC"):
        after = observe([*shared, complete("u", path="/"), complete("v", 500, path=path)])
        assert before["http_500"] == after["http_500"] == 1
        assert before["slow_non_error"] == 12 and not after["slow_non_error"]
        assert not remediate.improved(before, after)


@pytest.mark.parametrize("status", [403, 500])
def test_failed_route_needs_a_successful_get_for_credit(status):
    before = sample(status)
    for after in (sample(200, path="/"), sample(302), sample(200, method="POST")):
        assert after["resolved"]
        assert observation_stats.page_unchecked(before, after)
        assert not remediate.improved(before, after)
    partial = sample(200, slow=1)
    assert not partial["resolved"]
    assert remediate.improved(before, partial)
    assert remediate.improved(before, sample(200))


def test_first_window_missing_same_route_is_retested_and_explained(monkeypatch):
    before, gap, covered = sample(500), sample(200, path="/"), sample(200)
    result = record(monkeypatch, before, gap, covered, targets=("frontend",), outcome="resolved")
    (rnd,) = result["rounds"]
    assert rnd["observation_first"] == gap and rnd["kept"]
    lines, after = repair_evidence.verified_round(rnd, before, "batch")
    assert "没有观察到同一路径" in "\n".join(lines) and after == covered


def test_two_missing_windows_cannot_be_kept_or_silently_rebased(monkeypatch):
    before, gap = sample(500), sample(200, path="/")
    params = {"targets": ("frontend",), "outcome": "rounds_exhausted"}
    with pytest.raises(loop.VerificationError, match="previously failing page"):
        record(monkeypatch, before, gap, gap, gap, **params)
    (rnd,) = record(monkeypatch, before, gap, gap, before, **params)["rounds"]
    assert not rnd["kept"] and "GET /cart" in loop._trial_report(rnd)
    assert repair_evidence.verified_round(rnd, before, "batch")[1] == before
    for key in ("effective_observation", "after_rollback"):
        rnd[key] = rnd["trials"][0][key] = gap
    with pytest.raises(ValueError):
        repair_evidence.verified_round(rnd, before, "batch")
