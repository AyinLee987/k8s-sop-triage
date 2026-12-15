"""Synthetic anonymous observations only. No model, labels, saved traffic or RPCs."""

import copy
from itertools import product

import pytest

from triage.refusal_review import assess


def wave(rejected=240, ok=250, wait=None):
    data = {"rejected_ms": rejected, "ok_ms": [ok] * 3}
    if wait is not None:
        data["slot_us"] = [wait] * 3
    return data


def observe(r, b, shared, *, slot=False):
    # A possible experiment with slight per-order skew. R owns the slot first.
    waits = [r - i if shared else 1 for i in range(3)]
    data = {"rejected_ms": r + 4, "ok_ms": [max(b, w) + 4 + i for i, w in enumerate(waits)]}
    if slot:
        data["slot_us"] = [w * 1000 for w in waits]
    return data


def test_whole_observation_lattice_and_minimal_next_comparison():
    # Eight physical settings, all 16 subsets of the three comparisons and the baseline slot data.
    for r, b, shared in product((20, 240), (20, 240), (False, True)):
        full = {
            "short_refusal": observe(20, b, shared),
            "short_other": observe(r, 20, shared),
            "short_both": observe(20, 20, shared),
        }
        for see_r, see_b, see_both, slot in product((False, True), repeat=4):
            base = observe(r, b, shared, slot=slot)
            kwargs = {
                k: full[k] for k, visible in zip(full, (see_r, see_b, see_both), strict=True) if visible
            }
            prior = copy.deepcopy((base, kwargs))
            note = assess(base, **kwargs, slot=slot)
            assert (base, kwargs) == prior
            assert set(note) == {"verdict", "effect", "slot", "next", "reason"}
            assert note["slot"] == (
                "unobserved" if not slot else ("long" if shared and r == 240 else "short")
            )
            assert note["effect"] == (
                "unobserved"
                if not see_r
                else "indeterminate"
                if r == 20 or (not shared and b == 20)
                else "recovered"
                if b == 20
                else "still_slow"
            )
            expected, need = "inconclusive", []
            if r == 240 and (shared or b == 240):
                if not see_r:
                    need = ["short_refusal"]
                elif b == 20:
                    expected = "direct_recovery"
                elif not see_b:
                    need = ["short_other"]
                elif shared and not see_both:
                    need = ["short_both"]
                elif not slot:
                    need = ["slot"]
                else:
                    expected = "masked_by_parallel_wait" if shared else "other_only"
            assert (note["verdict"], note["next"]) == (expected, need)


def test_shared_wait_and_isolation_can_be_identical_even_after_short_refusal():
    # A fully determined threshold outcome in that branch still leaves two possible explanations.
    base, short_r = wave(), wave(20)
    partial = assess(base, short_refusal=short_r)
    assert partial["effect"] == "still_slow" and partial["next"] == ["short_other"]
    for short_b in (wave(240, 20), wave()):
        note = assess(base, short_refusal=short_r, short_other=short_b, short_both=wave(20, 20))
        assert note["verdict"] == "inconclusive" and note["next"] == ["slot"]
    assert assess(wave(wait=220000), slot=True)["next"] == ["short_refusal"]


def test_timing_bands_include_endpoints_but_short_slot_is_not_a_claim_of_zero():
    # Every successful request saves 40 ms in the first comparison and remains slow.
    note = assess(wave(180, 220, 80000), slot=True, short_refusal=wave(80, 180), short_other=wave(180, 80))
    assert note == {
        "verdict": "other_only",
        "effect": "still_slow",
        "slot": "short",
        "next": [],
        "reason": "other_sufficient_short_slot",
    }
    assert (
        assess(wave(180, 180, 180000), slot=True, short_refusal=wave(80, 80))["verdict"] == "direct_recovery"
    )
    assert assess(wave(180, 180), short_refusal=wave(80, 80))["slot"] == "unobserved"


@pytest.mark.parametrize("field", ["base", "short_refusal", "short_other", "short_both"])
@pytest.mark.parametrize("value", [80, 81, 179])
def test_one_fast_or_uncertain_order_prevents_a_uniform_slow_observation(field, value):
    data = {
        "base": wave(wait=200000),
        "short_refusal": wave(20),
        "short_other": wave(),
        "short_both": wave(20, 20),
    }
    if field == "base":
        # Preserve physically possible timings when reducing this order's duration.
        data["base"]["slot_us"][2] = 20000
    data[field]["ok_ms"][2] = value if field != "short_both" or value != 80 else 180
    note = assess(**data, slot=True)
    assert note["verdict"] == "inconclusive" and not note["next"]


@pytest.mark.parametrize("wait", [80001, 179999, 20000])
def test_one_ambiguous_or_unequal_slot_blocks_attribution(wait):
    data = wave(wait=200000)
    data["slot_us"][1] = wait
    note = assess(data, slot=True, short_refusal=wave(20), short_other=wave(), short_both=wave(20, 20))
    assert note["reason"] == "slot_unclear" and note["verdict"] == "inconclusive"


@pytest.mark.parametrize(
    "change,reason",
    [
        ({"short_refusal": wave(240, 20)}, "control_mismatch"),
        ({"short_other": wave(20)}, "control_mismatch"),
        ({"short_both": wave(240, 20)}, "control_mismatch"),
        ({"base": wave(140, 250, 1000)}, "baseline_unclear"),
        ({"short_refusal": wave(140)}, "control_unclear"),
        ({"short_both": wave(20)}, "residual_slow"),
        ({"base": wave(wait=7000)}, "slot_conflict"),
        ({"short_other": wave(240, 20)}, "slot_conflict"),
        ({"short_other": wave(240, 20), "short_refusal": wave(20, 20)}, "both_singles_sufficient"),
    ],
)
def test_contradictions_and_non_closing_comparisons_abstain(change, reason):
    data = {
        "base": wave(wait=200000),
        "short_refusal": wave(20),
        "short_other": wave(),
        "short_both": wave(20, 20),
    }
    note = assess(**(data | change), slot=True)
    assert note["verdict"] == "inconclusive" and note["reason"] == reason and note["next"] == []


@pytest.mark.parametrize(
    "invalid",
    [
        None,
        [],
        {},
        {"ok_ms": [200] * 3},
        {"rejected_ms": 240},
        wave() | {"condition": "private"},
        wave() | {"label": "private"},
        wave() | {"ok_ms": [180, 180]},
        wave() | {"ok_ms": [180] * 4},
        wave() | {"ok_ms": (180,) * 3},
        wave() | {"ok_ms": [True, 250, 250]},
        wave() | {"ok_ms": [180, 250, -1]},
        wave(False),
        wave(200.0),
        wave("240"),
        wave(float("nan")),
        wave(-1),
        wave(wait=200000),
    ],
)
def test_only_strict_anonymous_measurements_enter_the_assessment(invalid):
    with pytest.raises(ValueError) as error:
        assess(invalid)
    assert "private" not in str(error.value)
    if invalid is not None:
        with pytest.raises(ValueError):
            assess(wave(), short_refusal=wave(20, 20), short_both=invalid)


@pytest.mark.parametrize("waits", [None, [], [0, 0, False], [0, 0, -1], [0, 0, 181000]])
def test_slot_capture_is_opt_in_and_aligned(waits):
    base = {"rejected_ms": 240, "ok_ms": [301, 250, 180], "slot_us": waits}
    with pytest.raises(ValueError):
        assess(base, slot=True)
    with pytest.raises(ValueError):
        assess(wave(), slot=True)
    with pytest.raises(ValueError):
        assess(wave(), slot=1)
