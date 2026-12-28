import json

import pytest

from scripts import order_handoff_scores as s


def vote(**kwargs):
    return {
        "id": "001",
        "state": "M",
        "cart": "L",
        "timer": True,
        "numbers": [444, 90],
        "quote": "read",
    } | kwargs


def test_masked_disclosed_and_wrong_unique_pair():
    assert s.assess(vote(), "甲", False)[3:] == (1, 0, 0)
    assert s.assess(vote(), "甲", True)[3:] == (0, 0, 0)
    a = vote(state="U", numbers=[444.265])
    assert s.assess(a, "甲", False)[3:] == (0, 1, 0)
    assert s.assess(a, "甲", True)[3:] == (1, 0, 0)
    assert s.assess(a, "乙", True)[3:] == (0, 1, 1)
    assert s.assess(vote(state="U", numbers=[790.9]), "乙", True)[3:] == (0, 1, 0)
    assert s.assess(vote(numbers=[437.1, 791]), "乙", False)[3:] == (1, 0, 0)
    assert s.assess(vote(numbers=[444.265]), "甲", False)[3:] == (0, 0, 0)
    assert s.assess(vote(numbers=[444.265, 90.418, 97]), "甲", False)[3:] == (0, 0, 1)


def test_first_or_disagreement():
    assert s.first_error("0011", "LLLL") == 0
    assert s.first_error("0100", "NLLL") == 2
    assert s.first_error("0100", "XLLL") == 1
    assert s.first_error("?100", "LLLL") == -1
    assert s.first_error("0000", "AXLL") == -1
    assert s.consensus("U011", "U010") == "U01?"


@pytest.mark.parametrize(
    "updated",
    [
        {"timer": 1},
        {"quote": "unseen"},
        {"numbers": [False]},
        {"numbers": [float("nan")]},
        {"state": "XXX"},
        {"cart": ""},
    ],
)
def test_reject_unbound_vote(updated):
    with pytest.raises(ValueError):
        s.validate(vote(**updated), "read")


def test_snapshot_collapse_and_replay(tmp_path):
    results = {key: (None, {}) for key in s.run.design()}
    results["04"] = (
        {"versions": ["read"] * 4, "issues": []},
        {"usage": {"tokens": 50, "cached": 8, "seconds": 3}},
    )
    s.pack(tmp_path, results)
    for r in "ab":
        assert len(s.deck(results, r)) == 1
        (tmp_path / r / "votes.jsonl").write_text(json.dumps(vote()), encoding="utf8")
    table = list(s.rows(tmp_path, results))
    assert len(table) == 16
    assert table[0][4:] == ("",) * (len(s.COLUMNS) - 4)
    assert table[3][4:10] == ("MMMM", "LLLL", "1111", "1000", "0000", "0000")
    (tmp_path / "a" / "papers.jsonl").write_text("{}\n", encoding="utf8")
    with pytest.raises(ValueError, match="changed"):
        s.read(tmp_path, results, "a")


def test_published_intervals_survive_payment_precision():
    # Recovered from the printed prompt itself. Times are in microseconds.
    for diff1 in (-1000, 0, 1000):
        for diff2 in (-1000, 0, 1000):
            data = (
                [(315, 870581, "L"), (349117, 1217284, "T")],
                [(423848 + diff1, "L"), (777848 + diff2, "T")],
                [(425640, 425686), (779494, 779533)],
                [(869951, 870333), (1216614, 1216958)],
            )
            a = s.run.audit.matches(*data, currency=False)
            b = s.run.audit.matches(*data, currency=True)
            assert a == [(90418, 790928), (444265, 437081)]
            assert b == a[1:]
            for j, target in enumerate("甲乙"):
                assert [v[j] / 1000 for v in reversed(a)] == pytest.approx(
                    s.TARGETS[target], abs=0.001
                )


def test_disclosure_is_not_self_correction():
    import csv
    from collections import Counter
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "docs" / "ORDER_HANDOFF.csv"
    with path.open(encoding="utf8", newline="") as file:
        reader = csv.DictReader(file)
        assert tuple(reader.fieldnames) == s.COLUMNS
        data = list(reader)
    assert {
        v["session"]: (int(v["block"]), bool(int(v["shown"]))) for v in data
    } == s.run.design()
    assert Counter((v["shown"], v["state"], v["correct"]) for v in data) == {
        ("0", "MMMM", "0000"): 1,
        ("0", "MMMM", "1111"): 7,
        ("1", "MUUU", "1111"): 8,
    }
    assert [v["session"] for v in data if v["first_extra"] == "1"] == ["01"]
    assert all(
        v["cart"] == "LLLL"
        and v["timer"] == "1111"
        and v["issues"] == "0"
        and v["over"] == "0000"
        for v in data
    )
    assert sum(int(v["tokens"]) for v in data) == 1013034
