"""Independent adjustment, repeated source and partial response controls."""

from copy import deepcopy
from itertools import permutations

import pytest
from test_business_refusal_field import pack, trials
from test_refusal_partial import http, tail

from experiments.business import refusal_field as field
from experiments.business import refusal_options as lab
from triage import refusal_options


def _pattern(**pages):
    return refusal_options.inspect(http([200] * 3), pages, independent_wait=True)["pattern"]


@pytest.mark.parametrize("t", [0, 80, 81, 179, 180, 360])
@pytest.mark.parametrize("p", list(permutations((0, 1, 2))))
def test_two_fast_is_separate_from_all_fast(t, p):
    ms = [80, 10, t]
    event = http([ms[i] for i in p], 80)
    assert _pattern(short_refusal=event) == "unknown"
    assert _pattern(short_refusal=event, short_other=http([190] * 3)) == "refusal_single"
    assert _pattern(short_refusal=event, short_other=http([10] * 3)) == "either_single"
    result = refusal_options.inspect(http([200] * 3), {"short_refusal": event}, independent_wait=False)
    assert result["pattern"] == "refusal_without_alternative" and result["next"] is None
    assert result["responses"]["short_refusal"]["fast"] == 2 + (t <= 80)


def test_joint_only_needs_two_distinct_negative_singles():
    pages = {
        "short_refusal": http([230] * 3, 70),
        "short_other": http([200] * 3),
        "short_both": http([20, 30, 190], 20),
    }
    assert _pattern(**pages) == "joint_only"
    assert refusal_options.inspect(http([300] * 3), pages, independent_wait=False)["pattern"] == "unknown"
    for action in pages:
        assert _pattern(**{k: v for k, v in pages.items() if k != action}) == "unknown"
        for bad in ([79, 180, 200], [81, 150, 179]):
            invalid = deepcopy(pages)
            invalid[action]["ok_ms"] = bad
            assert _pattern(**invalid) == "unknown"
    pages["short_both"]["rejected_ms"] = 181
    assert _pattern(**pages) == "unknown"


@pytest.mark.parametrize("ms", [0, 120, 240])
def test_same_source_is_not_an_independent_negative_control(ms):
    data = tail(ms) if ms else pack(trials())
    original = deepcopy(data)
    old = field.compare(data, partial=True)["by_extra_budget"][-1]
    report = lab.compare(data)
    assert report["counts"]["reads"] == old["reads"]
    assert report["counts"]["whole"] == old["correct"] == (0 if ms else 5)
    assert report["counts"]["named_patterns"] == 4
    assert report["counts"]["repeated"] == 2
    assert report["counts"]["proposed_extra"] == report["counts"]["same_source_extra"] == 1
    assert report["counts"]["partial_classified"] == (5 if ms else 0)
    assert report["counts"]["without_alternative"] == 2
    assert report["patterns"] == dict.fromkeys(lab.EXPECTED.values(), 1)
    assert data == original


@pytest.mark.parametrize("name", list(lab.EXPECTED))
def test_upstream_measurements_must_agree_on_whether_the_other_delay_exists(name):
    data = pack(trials())
    row = data["trials"][0][name]["rows"][1]
    row["own_us"] = 0 if row["own_us"] else 1
    result = lab.compare(data)
    assert result["counts"]["wrong_exposure"] >= 1
    assert result["counts"]["unknown"] >= 1


@pytest.mark.parametrize("mode", ["missing", "misplaced", "invalid"])
def test_missing_or_uncertified_pages_cannot_be_used(mode):
    data = pack(trials())
    page = data["trials"][0]["G001"]
    if mode == "missing":
        del data["trials"][0]["G001"]
    elif mode == "misplaced":
        page["source"] += "x"
    else:
        page["rows"][2]["status"] = False
    report = lab.compare(data)
    assert report["counts"]["unknown"] and not report["counts"]["different"]


def test_empty_batch_keeps_denominator_and_reveals_no_group():
    data = pack(trials())
    data["trials"][0] = None
    report = lab.compare(data)
    assert report["counts"]["unknown"] == report["counts"]["cases"] == 5
    assert not report["counts"]["reads"]


def _full():
    return {
        "short_refusal": http([200] * 3, 70),
        "short_other": http([210] * 3),
        "short_both": http([200] * 3, 70),
        "release_background": http([205] * 3),
        "release_and_other": http([75, 80, 190]),
    }


@pytest.mark.parametrize("damage", ["gray", "rejection", "one_fast", "clean"])
@pytest.mark.parametrize("key", list(_full()))
def test_all_return_orders_match_even_if_one_page_is_unclear(key, damage):
    pages = _full()
    if damage == "gray":
        pages[key]["ok_ms"] = [81, 179, 180]
    if damage == "one_fast":
        pages[key]["ok_ms"] = [80, 180, 190]
    if damage == "rejection":
        pages[key]["rejected_ms"] = 120
    before = deepcopy(pages)

    def inspect(order):
        return refusal_options.inspect(http([200] * 3), dict(order), independent_wait=True)

    result = inspect(pages.items())
    assert result["next"] is None
    assert result["pattern"] == ("background_joint" if damage == "clean" else "unknown")
    if damage == "rejection":
        assert not result["responses"]
    else:
        assert list(result["responses"]) == list(pages)
        if damage == "gray":
            assert result["responses"][key] == {"fast": 0, "gray": 2, "slow": 1}
        if damage == "one_fast":
            assert result["responses"][key] == {"fast": 1, "gray": 0, "slow": 2}
    for order in permutations(pages.items()):
        other = inspect(order)
        assert other == result and list(other["responses"]) == list(result["responses"])
    assert before == pages


@pytest.mark.parametrize("baseline", [None, http([15] * 3), http([180] * 3)])
@pytest.mark.parametrize("unclear", [http([180] * 3), http([100] * 3, 70)])
def test_early_unknown_cannot_hide_malformed_measurement(baseline, unclear):
    pages = {"short_refusal": unclear, "short_other": http([100, True, 210])}
    for order in permutations(pages.items()):
        with pytest.raises(ValueError):
            refusal_options.inspect(baseline, dict(order), independent_wait=True)
