"""Scope source reuse to an immutable round and an authenticated projection."""

import pytest
from test_business_refusal_field import pack, trials
from test_refusal_partial import tail

from experiments.business import refusal_budget as budget
from experiments.business import refusal_field as field
from experiments.business import refusal_options as patterns


@pytest.mark.parametrize("ms", [0, 120, 240])
def test_reuse_never_counts_logical_queries_as_extra_reads(ms):
    data = tail(ms) if ms else pack(trials())
    study = budget.compare(data)["by_limit"]
    old = field.compare(data)["by_extra_budget"][-1]
    secondary = patterns.compare(data)["counts"]
    for cap, row in enumerate(study):
        for mode in ("named", "source"):
            fees = row[mode]
            assert fees["requested"] == fees["reads"] + fees["reused"] + fees["blocked"]
            assert fees["reads"] <= 5 * cap and not fees["different"]
        assert row["source"]["reads"] <= row["named"]["reads"]
        for key in ("whole_loss", "whole_changed", "pattern_loss", "pattern_changed"):
            assert row["pairs"][key] == 0
    assert study[3]["source"]["reads"] == study[3]["named"]["reads"] == (12 if ms else 13)
    assert study[3]["pairs"]["pattern_gain"] == 1
    assert study[3]["pairs"]["whole_gain"] == int(not ms)
    last = study[-1]
    assert last["named"]["whole"] == old["correct"]
    assert last["source"]["pattern"] == secondary["as_designed"]
    assert last["named"]["reads"] == old["reads"] == last["source"]["reads"] + 2


def _run(data, idx=0, cap=6):
    return budget._case(data["trials"][idx], f"{data['batch']}/{data['profile']}/{idx}", "H110", cap, True)


def test_read_keys_are_bound_to_http_vs_slot(monkeypatch):
    calls = []
    original = field._reader

    def wrap(*args, **kwargs):
        read, keys, issues, pages = original(*args, **kwargs)

        def spy(name):
            calls.append(name)
            return read(name)

        return spy, keys, issues, pages

    monkeypatch.setattr(field, "_reader", wrap)
    result, secondary, stats = _run(pack(trials()), cap=3)
    assert result == "background_sufficient" and secondary == "background_without_alternative"
    assert calls == ["baseline", "short_refusal", "slot", "release_background"]
    assert stats["reads"] == 3 and stats["reused"] == 2


@pytest.mark.parametrize("problem", ["slot", "swapped", "invalid", "missing"])
def test_duplicate_http_does_not_stand_in_for_a_missing_or_corrupt_measurement(problem):
    data = tail(120, blocks=2)
    assert _run(data)[1] == "background_without_alternative"
    other = data["trials"][1]
    if problem == "slot":
        del other["H110"]["rows"][1]["slot_us"]
    elif problem == "swapped":
        other["H010"] = data["trials"][0]["H010"]
    elif problem == "invalid":
        other["H010"]["rows"][2]["status"] = False
    else:
        del other["H010"]
    verdict, pattern, stats = _run(data, idx=1)
    assert (verdict, pattern) == ("inconclusive", "unknown")
    assert stats["unavailable"] == 1 and stats["reads"] == (2 if problem == "slot" else 3)
    assert _run(data)[1] == "background_without_alternative"


@pytest.mark.parametrize("cap", [False, -1, 1.0, 7, [], None])
def test_bad_budget_before_any_lookup(cap):
    with pytest.raises(ValueError):
        budget._case({}, None, None, cap, True)


@pytest.mark.parametrize("row", [1, 2, 3])
@pytest.mark.parametrize("reuse", [True, False])
@pytest.mark.parametrize("cap", [0, 3, 6])
@pytest.mark.parametrize("arm", list(patterns.EXPECTED))
def test_contradictory_baseline_is_never_used_to_schedule_controls(arm, cap, reuse, row):
    data = pack(trials())
    block = data["trials"][0]
    item = block[arm]["rows"][row]
    item["own_us"] = 0 if item["own_us"] else 1
    assert field._valid(block[arm]["rows"], False)
    origin = f"{data['batch']}/{data['profile']}/0"
    verdict, pattern, fees = budget._case(block, origin, arm, cap, reuse)
    assert (verdict, pattern) == ("inconclusive", "unknown")
    assert fees["wrong_exposure"] == fees["unavailable"] == 1
    assert fees["requested"] == fees["reads"] == fees["reused"] == 0
    response, counts = patterns._case(block, origin, arm)
    assert response == "unknown" and counts["wrong_exposure"] == 1
    assert not counts["reads"] and not counts["whole"]


def test_source_gain_with_wrong_independent_wait_is_withdrawn_from_the_pair():
    data = pack(trials())
    before = budget.compare(data)["by_limit"][3]
    data["trials"][0]["H110"]["rows"][1]["own_us"] = 1
    after = budget.compare(data)["by_limit"][3]
    assert before["pairs"]["whole_gain"] == before["pairs"]["pattern_gain"] == 1
    assert after["pairs"]["whole_gain"] == after["pairs"]["pattern_gain"] == 0
    for counts in (after["named"], after["source"]):
        # H110 is also the control for H111 with the other delay removed.
        assert counts["wrong_exposure"] == counts["unavailable"] == 2
        assert counts["cases"] == 5


@pytest.mark.parametrize("reuse,needed", [(True, 3), (False, 5)])
def test_budget_caps_do_not_disclose_late_bad_comparison(reuse, needed):
    data = pack(trials())
    block = data["trials"][0]
    origin = f"{data['batch']}/{data['profile']}/0"

    def run(limit):
        return budget._case(block, origin, "H110", limit, reuse)

    before = run(needed - 1)
    item = block["H010"]["rows"][2]
    item.update(own_us=1, total_us=max(1, item["total_us"]))
    assert field._valid(block["H010"]["rows"], False)
    assert before == run(needed - 1) and before[-1]["blocked"] == 1
    assert not before[-1]["unavailable"] and not before[-1]["wrong_exposure"]
    verdict, pattern, stats = run(needed)
    assert (verdict, pattern) == ("inconclusive", "unknown")
    assert stats["reads"] == needed and stats["wrong_exposure"] == 1
    assert stats["unavailable"] == 1 and not stats["blocked"]
