"""Synthetic R359 slot assignments."""

import json
from copy import deepcopy

import pytest

from scripts.joint_receipts_score import TARGET, evaluate


def votes():
    return {
        f"{a}{i}": {TARGET: 5}
        if i in ({1, 5} if a == "N" else {1, 2, 3, 5, 6, 7})
        else {}
        for a in "FABNK"
        for i in range(1, 9)
    }


def test_boundary_and_visibility():
    data = votes()
    original = deepcopy(data)
    result = evaluate(data, True)
    assert original == data and result == json.loads(json.dumps(result))
    assert result["advance"] and all(result["gate"].values())
    assert result["interaction"] == -0.5
    assert result["delta"] == {"A_N": 4, "B_N": 4, "K_N": 4}
    assert result["arms"]["K"]["halves"] == [3, 3]
    assert not evaluate(data, False)["advance"]


def test_target_misses_and_extra_services_are_separate_from_missing_slots():
    data = votes()
    data["N2"] = {TARGET: 7, "other": 3, "second": 3}
    data["N3"] = {"other": 5}
    data["N4"] = None
    result = evaluate(data, True)
    row = result["arms"]["N"]
    assert (row["valid"], row["invalid"], row["empty"]) == (7, 1, 3)
    assert (row["hit"], row["miss"], row["exact"]) == (3, 4, 2)
    assert row["extra"] == 2 and row["extra_items"] == 3
    assert row["refs"] == {"5": 2, "7": 1}
    assert row["all_refs"] == {"3": 2, "5": 3, "7": 1}
    assert not result["gate"]["complete"] and not result["advance"]


@pytest.mark.parametrize("arm", "ABK")
def test_strictly_ahead_in_both_halves(arm):
    data = votes()
    data["N5"], data["N2"] = {}, {TARGET: 4}
    data[arm + "3"], data[arm + "8"] = {}, {TARGET: 4}
    result = evaluate(data, True)
    assert result["gate"]["high"] and result["gate"]["low"]
    assert not result["gate"]["halves"] and not result["advance"]


@pytest.mark.parametrize("key", ["F1", "A3", "B6", "K7", "N7"])
def test_each_threshold_is_required(key):
    data = votes()
    data[key] = {} if data[key] else {TARGET: 5}
    assert not evaluate(data, True)["advance"]


@pytest.mark.parametrize("bad", [0, -1, True, 2.0])
def test_bad_citation_and_unregistered_slots_rejected(bad):
    data = votes()
    data["B1"] = {TARGET: bad}
    with pytest.raises(ValueError):
        evaluate(data, True)
    del data["B1"]
    with pytest.raises(ValueError):
        evaluate(data, True)
