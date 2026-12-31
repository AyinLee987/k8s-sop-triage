"""Synthetic R358 comparisons with preassigned exact counts."""

import json
from copy import deepcopy

import pytest

from scripts.log_index_score import evaluate


def votes(**counts):
    return {
        name + str(i): ({"currencyservice": 2} if i <= n else {})
        for name, n in counts.items()
        for i in range(1, 5)
    }


def multi_case():
    data = votes(FR=3, FZ=3, DR=1, DZ=3)
    data["DZ1"] = {"currencyservice": 0}
    data["DZ2"] = {"currencyservice": 0}
    return data


def test_first_phase_only_at_exact_thresholds():
    data = multi_case()
    old = deepcopy(data)
    result = evaluate(data)
    assert old == data and result == json.loads(json.dumps(result))
    assert result["proceed"] and result["multi"]
    assert not result["index"] and not result["body"]
    assert result["delta"]["D_gain"] == result["delta"]["shrink"] == 2
    assert result["arms"]["DZ"]["exact_zero_runs"] == ["DZ1", "DZ2"]
    assert result["arms"]["DR"]["empty"] == 3


def test_multi_needs_both_real_zero_citations_and_gap_shrinkage():
    data = multi_case()
    data["FZ4"] = {"currencyservice": 4}
    assert not evaluate(data)["multi"]
    data["FZ4"] = {}
    data["DZ2"] = {"currencyservice": 1}
    data["DZ4"] = {"currencyservice": 0, "cart": 0, "other": 0}
    result = evaluate(data)
    assert not result["multi"]
    arm = result["arms"]["DZ"]
    assert arm["exact_zero"] == 1 and arm["zero"] == 2
    assert arm["extra_runs"] == ["DZ4"] and len(arm["extra_items"]) == 2


def test_first_phase_invalid_prevents_both_first_phase_decisions():
    data = multi_case()
    data["DR4"] = None
    result = evaluate(data)
    assert not result["proceed"] and not result["multi"]
    assert result["arms"]["DR"]["invalid_runs"] == ["DR4"]
    assert result["arms"]["DR"]["empty"] == 2


def test_index_only_citation_depends_on_masked_page_and_arm():
    data = votes(FR=4, FZ=3, DR=1, DZ=0, IR=3, IZ=2, MR=3, MZ=3)
    data["IR1"] = data["FR1"] = {"currencyservice": 13}
    data["MZ1"] = data["IZ1"] = {"currencyservice": 8}
    result = evaluate(data)
    assert result["index"] and not result["body"]
    assert result["arms"]["IR"]["index_only_runs"] == ["IR1"]
    assert result["arms"]["MZ"]["index_only_runs"] == ["MZ1"]
    assert not result["arms"]["IZ"]["index_only"]
    assert not result["arms"]["FR"]["index_only"]
    data["IZ2"] = {}
    assert not evaluate(data)["index"]


def test_body_requires_each_mode_and_resolves_overlapping_signals():
    data = votes(FR=3, FZ=3, DR=0, DZ=0, IR=2, IZ=2, MR=4, MZ=4)
    result = evaluate(data)
    assert result["body"] and result["index_signal"] and not result["index"]
    data["MZ4"] = {}
    assert not evaluate(data)["body"]
    data["IZ2"] = {}
    assert evaluate(data)["body"]
    data["FZ3"] = {}
    assert not evaluate(data)["body"]


@pytest.mark.parametrize("missing", ["MR4", "IZ4"])
def test_second_phase_missing_cannot_advance_or_revoke_first_phase(missing):
    data = {**multi_case(), **votes(IR=1, IZ=1, MR=3, MZ=3)}
    assert evaluate(data)["body"]
    data[missing] = None
    result = evaluate(data)
    assert result["proceed"] and result["multi"]
    assert not result["index"] and not result["body"]


def test_invalid_format_or_required_zero_is_not_an_implicit_missing_answer():
    data = multi_case()
    data["FR1"] = {"currencyservice": 0}
    with pytest.raises(ValueError):
        evaluate(data)
    del data["FR1"]
    with pytest.raises(ValueError):
        evaluate(data)
