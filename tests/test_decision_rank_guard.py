"""Visible global ranks must be compatible with counts before they support a diagnostic suggestion."""

from copy import deepcopy

import pytest
from test_decision_qualification import _pending
from test_decision_scope import _scenario
from test_diagnosis_draft import answer, broken
from test_symptom_scope import decision

from triage import (
    decision_previews,
    decision_review,
    decision_scope,
    decision_text,
    latency_claim,
    population_ranks,
    remediate,
    symptom_scope,
    traffic_scope,
)

_TEMPLATES = (None, *traffic_scope.HTTP_SUMMARIES)
_TRIPLES = [
    ((200, 200, 200), True),
    ((180, 200, 200), True),
    ((20, 200, 200), False),
    ((179, 200, 200), False),
    ((201, 200, 200), False),
    ((180, 199, 200), False),
    ((180, 200, 201), False),
    ((200, 200, 199), False),
]


def _example(card, revision, ranks, checkout):
    history, report = _scenario(card)
    stats = {
        "seconds": 150,
        "requests": 10,
        "slow_180ms": 10,
        "share_slow": 1.0,
        "p50_ms": ranks[0],
        "p90_ms": ranks[1],
        "p99_ms": ranks[2],
        "http_500": int(card),
        "checkout_p50_ms": 200 if checkout else None,
        "checkout_attempts": 2,
        "checkout_failed": int(card),
        "card_rejected": int(card),
    }
    if revision:
        stats["summary_revision"] = revision
    if revision == traffic_scope.SUMMARY_REVISION:
        stats["seconds_basis"] = traffic_scope.ELAPSED
    history[0]["content"] = (
        history[0]["content"].splitlines()[0]
        + "\n"
        + symptom_scope.MARKER
        + remediate.describe(stats, checkout=checkout)
    )
    return history, _pending(report, True)


def _facts(card):
    return {
        "claim": "root_causes.1",
        "kind": "card_rejection" if card else "http_500_burst",
        "method": "POST" if card else "GET",
        "path": "/cart/checkout" if card else "/cart",
        "failed": {"count": 1 if card else 4},
    }


@pytest.mark.parametrize("revision", _TEMPLATES)
@pytest.mark.parametrize("card", [False, True])
@pytest.mark.parametrize("checkout", [False, True])
@pytest.mark.parametrize("ranks,valid", _TRIPLES)
def test_guard_includes_same_rank_constraints_and_preserves_rounded_boundary(
    revision, card, checkout, ranks, valid
):
    # With 10 values both global p90 and p99 read the last slot. Integer
    # witnesses for the controls are six copies of p50 and four of 200.
    history, pending = _example(card, revision, ranks, checkout)
    prompt = history[0]["content"]
    record = {"messages": [*history, pending], "prompt": prompt, "result": pending["content"]}
    before = deepcopy(record)
    counts = symptom_scope.monitor(record)
    assert counts["slow"] == counts["requests"] == 10
    assert population_ranks.checked_counts(record) == (counts if valid else None)
    assert bool(population_ranks.read(record)) is valid
    assert bool(latency_claim.identify(record, _facts(card))) is valid
    assert bool(decision_scope.review(history, pending)) is valid
    assert bool(decision_text.preview(history, pending, prompt=prompt)) is valid
    assert before == record


@pytest.mark.parametrize("card", [False, True])
@pytest.mark.parametrize("revision", _TEMPLATES)
def test_inconsistent_measurement_blocks_the_scope_hint_but_not_an_independent_format_review(card, revision):
    history, pending = _example(card, revision, (20, 200, 200), True)
    before = decision_review.review(history[:2])
    note = decision_review.review([*history, pending])
    assert note["state"] == "answer" and "symptom_check" not in note
    normal = decision_previews.inspect([*history, pending], prompt=history[0]["content"])
    assert normal["answer"] is None and not normal["wording_hint_only"]
    alternate = {**pending, "content": answer(broken())}
    damaged = decision_previews.inspect([*history, alternate], prompt=history[0]["content"])
    assert damaged["answer"]["kind"] == "punctuation"
    assert decision_review.review(history[:2]) == before and before["state"] == "tools"


@pytest.mark.parametrize("card", [False, True])
@pytest.mark.parametrize("revision", _TEMPLATES)
def test_archived_review_uses_the_same_gate(card, revision):
    record, trace, observations = decision(card)
    for center in (20, 200):
        history, _ = _example(card, revision, (center, 200, 200), True)
        record["messages"][0]["content"] = history[0]["content"]
        view = symptom_scope.inspect(record, trace, observations)
        assert bool(view["separate"]) == (center == 200)
        assert bool(view["measurement"]) == (center == 200)


def test_a_rounded_180_does_not_by_itself_require_a_slow_request():
    # The displayed values may all be rounded from 179.75 ms.
    history, pending = _example(False, traffic_scope.SUMMARY_REVISION, (180, 180, 180), False)
    prompt = history[0]["content"].replace("其中 10 个耗时", "其中 0 个耗时").replace("100.0%", "0.0%")
    record = {"messages": [{"role": "user", "content": prompt}, pending]}
    assert population_ranks.checked_counts(record)["slow"] == 0


@pytest.mark.parametrize("revision", _TEMPLATES)
def test_no_rank_only_decisions_or_hidden_counter_override(revision):
    history, pending = _example(True, revision, (20, 200, 200), True)
    record = {"messages": [*history, pending], "p50_ms": 200, "observation": {"p50_ms": 200}}
    assert population_ranks.checked_counts(record) is None
    assert population_ranks.checked_counts(None) is None
