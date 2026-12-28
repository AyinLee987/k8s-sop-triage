from itertools import product

import pytest

from scripts.fv_removal_veto import BITS, STATES, VIEWS, blind_gate, compare


def record(n, label="extra", **updates):
    return {
        "case": "FV01",
        "author": "sol",
        "slot": str(n),
        "label": label,
        **dict.fromkeys(BITS, "0"),
        **dict.fromkeys(VIEWS, "无关"),
        **updates,
    }


def test_exhaustive_blind_policy():
    for readings in product(STATES, repeat=4):
        answer = blind_gate(False, *readings)
        assert not answer["zero"]
        assert answer["strict"] == (readings == ("无关",) * 4)
        assert answer["wide"] == (
            readings in [("无关",) * 4, ("未提", "无关") * 2, ("无关", "未提") * 2]
        )
    with pytest.raises(ValueError):
        blind_gate(True, None, "无关", "无关", "无关")


def test_never_credits_a_veto_for_unproposed_removal():
    case = [record(2, base1="1", base2="1", zero=1), record(3, "cause", body1="归因")]
    r = compare(case)
    assert r["profiles"]["base1"]["wide"]["held"] == [0, 0, 0]
    assert r["profiles"]["all"]["wide"]["held"] == [0, 1, 0]
    assert r["agreement"]["base"]["proposed"] == 1
    assert r["profiles"]["base1"]["zero"]["allowed"] == [1, 0, 0]


def test_unknowns_and_invalid_actions_remain_separate():
    case = [
        record(2, "unknown", path1="1", path2="1"),
        record(3, body1="未提", body2="未提", path1="1", path2="invalid"),
    ]
    r = compare(case)
    assert r["agreement"]["path"]["allowed"] == [0, 0, 1]
    assert r["profiles"]["path1"]["none"]["reports"] == 1
    assert r["profiles"]["path2"]["none"]["held"] == [0, 0, 1]
    assert r["invalid"] == [("FV01", "sol", "3", "path2")]
    assert r["strict_wide_diff"] == [("FV01", "sol", "3")]
    assert r["profiles"]["path1"]["wide"]["extra_vs_zero"] == [1, 0]


def test_opposite_replacements_and_deduplicated_report():
    r = compare([record(2), record(3, body1="待查", zero=1)])
    assert r["profiles"]["all"]["wide"]["extra_vs_zero"] == [1, 1]
    assert r["profiles"]["all"]["none"]["reports"] == 1
    assert r["strict_wide_diff"] == []


@pytest.mark.parametrize(
    "records",
    [
        [record(2), record(2)],
        [record(2, scope2=None)],
        [record(2, zero="invalid")],
        [record(2, "indeterminate")],
    ],
)
def test_inconsistent_archive(records):
    with pytest.raises(ValueError):
        compare(records)
