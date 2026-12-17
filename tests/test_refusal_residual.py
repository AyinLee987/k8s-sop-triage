"""Anonymous synthetic waves. The extra investigation may only use the selected prefix."""

from copy import deepcopy

import pytest

from triage.refusal_residual import review

STEPS = ["short_refusal", "short_other", "short_both", "slot", "release_background", "release_and_other"]


def _wave(rejected, ok):
    return {"rejected_ms": rejected, "ok_ms": [ok] * 3}


def _run(expected, *, changes=None, budget=6, base=None):
    pages = {
        "short_refusal": _wave(5, 245),
        "short_other": _wave(244, 246),
        "short_both": _wave(6, 247),
        "slot": [240000, 239900, 240300],
        "release_background": _wave(246, 245),
        "release_and_other": _wave(244, 5),
        **(changes or {}),
    }
    baseline = _wave(246, 246) if base is None else base
    before = deepcopy((baseline, pages))
    seen = []

    def read(name):
        assert len(seen) < expected, "unexpected query after evidence or budget cutoff"
        assert name == STEPS[len(seen)]
        seen.append(name)
        return pages[name]

    result = review(baseline, read, budget=budget)
    assert result["queries"] == seen == STEPS[:expected]
    assert (baseline, pages) == before
    return result["verdict"]


def test_releasing_background_alone_already_restores_all_orders():
    assert _run(5, changes={"release_background": _wave(180, 80)}) == "background_sufficient"


def test_parallel_wait_requires_joint_release_and_a_persistently_slow_refusal():
    assert _run(6, changes={"slot": [180000] * 3}) == "background_and_other"


def test_budget_only_exposes_the_available_prefix():
    for limit in range(6):
        assert _run(limit, budget=limit) == "inconclusive"
    assert _run(5, changes={"release_background": _wave(244, 6)}, budget=5) == "background_sufficient"


@pytest.mark.parametrize("step", STEPS)
def test_missing_measurement_counts_as_a_read_and_cannot_be_skipped(step):
    assert _run(STEPS.index(step) + 1, changes={step: None}) == "inconclusive"


@pytest.mark.parametrize(
    ("step", "observed"),
    [
        ("short_refusal", _wave(5, 6)),
        ("short_other", _wave(246, 6)),
        ("short_both", _wave(5, 6)),
        ("short_both", _wave(246, 246)),
        ("slot", [5000] * 3),
        ("slot", [190000, 190000, 179999]),
        ("release_background", _wave(6, 6)),
        ("release_background", {"rejected_ms": 246, "ok_ms": [6, 6, 246]}),
        ("release_and_other", _wave(6, 6)),
        ("release_and_other", _wave(246, 81)),
        ("release_and_other", _wave(246, 246)),
    ],
)
def test_recovery_elsewhere_wrong_comparison_or_ambiguous_evidence_stops_the_extension(step, observed):
    assert _run(STEPS.index(step) + 1, changes={step: observed}) == "inconclusive"


def test_no_extra_investigation_of_fast_or_unclear_baselines():
    for base in [_wave(5, 246), _wave(246, 6), _wave(179, 246)]:
        assert _run(0, base=base) == "inconclusive"


def test_invalid_budget_does_not_issue_even_one_request():
    for invalid in (-1, 7, True, 1.5):
        with pytest.raises(ValueError):
            _run(0, budget=invalid)


def test_invalid_or_label_bearing_baseline_rejected_before_query():
    for data in ({**_wave(246, 246), "owner": "worker"}, _wave(-1, 246), _wave(True, 246)):
        with pytest.raises(ValueError):
            _run(0, base=data)


def test_slot_requires_three_aligned_integer_microsecond_durations_inside_the_http_wave():
    for durations in ([180000], [180000, False, 180000], [-1] * 3, [247000] * 3):
        with pytest.raises(ValueError):
            _run(4, changes={"slot": durations})


def test_malformed_anonymous_release_page_is_not_evidence():
    for data in (_wave(246, False), _wave(246, -1), {"ok_ms": [6] * 3}, {**_wave(246, 6), "answer": True}):
        with pytest.raises(ValueError):
            _run(5, changes={"release_background": data})
