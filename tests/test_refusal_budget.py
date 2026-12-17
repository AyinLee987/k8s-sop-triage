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

    def wrap(*args):
        read, keys, issues, pages = original(*args)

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
