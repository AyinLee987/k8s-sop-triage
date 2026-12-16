"""Anonymous checkout measurements. Only synthetic in-memory controls are available."""

from copy import deepcopy

import pytest
from test_business_refusal import trials
from test_refusal_review import wave

from experiments.business import refusal_analysis as report
from triage import refusal_review

PATH = ["slot", "short_refusal", "short_other"]


def _pages():
    return {"slot": [0, 1, 80_000], "short_refusal": wave(80, 180), "short_other": wave(180, 80)}


def _check(base, pages, queries, decision="hold", **options):
    before = deepcopy((base, pages))
    calls = []

    def read(key):
        calls.append(key)
        assert calls == queries[: len(calls)]
        return pages(key) if callable(pages) else pages[key]

    result = refusal_review.review_scope(base, read, **options)
    assert result == {"decision": decision, "queries": queries}
    assert calls == queries and before == (base, pages)
    return result


def test_equal_http_waves_have_the_same_separation_set_as_full_valid_investigations():
    block = trials()["trials"][0]
    original = deepcopy(block)
    old, narrow = {}, {}
    old_reads = 0
    for arm in ("G011", "G110", "G111"):
        rows = block[arm]
        base = report._http(rows)
        assert base == {"rejected_ms": 246, "ok_ms": [246] * 3}
        read = report._reader(rows, report._controls(block, arm))
        history = report.investigate(base, read, budget=4)
        old[arm] = history[-1]["verdict"]
        old_reads += len(history)
        allowed = PATH if arm == "G011" else ["slot"]
        narrow[arm] = _check(base, read, allowed, "separate" if arm == "G011" else "hold")
    assert (
        {k for k, v in narrow.items() if v["decision"] == "separate"}
        == {k for k, v in old.items() if v == "other_only"}
        == {"G011"}
    )
    # Identical short-circuits cannot distinguish direct from masked recovery.
    assert narrow["G110"] == narrow["G111"]
    assert (old["G110"], old["G111"]) == ("direct_recovery", "masked_by_parallel_wait")
    assert old_reads == 8 and sum(len(row["queries"]) for row in narrow.values()) == 5
    assert block == original


@pytest.mark.parametrize("budget", range(4))
def test_a_partial_prefix_never_authorizes_separation(budget):
    _check(wave(), _pages(), PATH[:budget], "separate" if budget == 3 else "hold", budget=budget)


@pytest.mark.parametrize("budget", [-1, 4, False, True, 2.0, "3", None])
def test_invalid_budget_fails_before_reading(budget):
    with pytest.raises(ValueError):
        refusal_review.review_scope(wave(), lambda key: pytest.fail(key), budget=budget)


@pytest.mark.parametrize("missing", PATH)
def test_missing_response_is_not_retried_or_bypassed(missing):
    pages = _pages()
    pages[missing] = None
    _check(wave(), pages, PATH[: PATH.index(missing) + 1])


@pytest.mark.parametrize(
    "base", [wave(80), wave(81), wave(ok=80), wave(ok=179), {"rejected_ms": 180, "ok_ms": [80, 180, 180]}]
)
def test_no_request_for_fast_or_unclear_baseline(base):
    _check(base, {}, [])


@pytest.mark.parametrize(
    "key,page",
    [
        ("slot", [0, 80_001, 0]),
        ("slot", [0, 180_000, 0]),
        ("slot", [180_000] * 3),
        ("short_refusal", wave(80, 80)),
        ("short_refusal", wave(80, 179)),
        ("short_refusal", wave(180, 180)),
        ("short_refusal", {"rejected_ms": 80, "ok_ms": [180, 180, 80]}),
        ("short_other", wave(80, 80)),
        ("short_other", wave(180, 180)),
        ("short_other", {"rejected_ms": 180, "ok_ms": [80, 81, 80]}),
    ],
)
def test_unresolved_conflicting_or_mixed_controls_stop_at_the_first_blocking_measurement(key, page):
    _check(wave(), _pages() | {key: page}, PATH[: PATH.index(key) + 1])


@pytest.mark.parametrize(
    "base",
    [
        wave(wait=0),
        wave() | {"arm": "G011"},
        wave(rejected=True),
        wave(ok=-1),
        {"ok_ms": [180] * 3},
        {"rejected_ms": 180, "ok_ms": [180, 180]},
    ],
)
def test_base_cannot_supply_the_slot_in_advance_or_borrow_a_group_label(base):
    with pytest.raises(ValueError):
        refusal_review.review_scope(base, lambda key: pytest.fail(key))


@pytest.mark.parametrize(
    "key,page",
    [
        ("slot", [0, 0]),
        ("slot", [0, False, 0]),
        ("slot", [0, 0, 251_000]),
        ("slot", {"slot_us": [0] * 3}),
        ("short_refusal", wave(80, 180, 0)),
        ("short_refusal", wave(80.0, 180)),
        ("short_other", wave(180, True)),
        ("short_other", wave(180, 80) | {"expected": "other_only"}),
    ],
)
def test_a_malformed_requested_page_is_an_input_error_not_a_missing_measurement(key, page):
    pages = _pages() | {key: page}
    with pytest.raises(ValueError):
        refusal_review.review_scope(wave(), pages.__getitem__)


def test_other_only_at_the_threshold_does_not_imply_zero_latency_contribution():
    base = wave(180, 220)
    pages = _pages()
    _check(base, pages, PATH, "separate")
    # Successful orders got 40 ms faster when rejection processing was shortened.
    assert [a - b for a, b in zip(base["ok_ms"], pages["short_refusal"]["ok_ms"], strict=True)] == [40] * 3
    # The policy never observes an extra joint control. A contradictory one would
    # invalidate the full comparison, so the equivalence assumes valid controls.
    full = refusal_review.assess(
        {**base, "slot_us": pages["slot"]},
        slot=True,
        short_refusal=pages["short_refusal"],
        short_other=pages["short_other"],
        short_both=wave(80, 180),
    )
    assert full["verdict"] == "inconclusive" and full["reason"] == "residual_slow"
