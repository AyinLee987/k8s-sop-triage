import json
from itertools import product

import pytest

from scripts import reference_scope_summary as s


def sample():
    return [
        {
            "case": case,
            "scope": scope,
            "swap": swap,
            "repeat": repeat,
            "answers": {
                tag: {"cpu": ["对", "对"], "network": ["对", "对"], "extras": 0}
                for tag in "AB"
            },
        }
        for case, scope, swap, repeat in product(
            ("FL04", "FL08"), (0, 1), (0, 1), (1, 2)
        )
    ]


def test_archived_decisions_and_directions():
    rows = json.loads(s.FILE.read_text(encoding="utf8"))
    res = s.analyze(rows)
    assert res["complete"] and not res["gate"]
    for metric in res["metrics"].values():
        for axis in ("repeat", "swap", "scope"):
            assert metric[axis]["changed"] == 0
            assert metric[axis]["pairs"] == 16
    assert res["metrics"]["pass"]["totals"] == [4, 4]
    assert res["by_answer"]["FL08/B"]["pass"]["totals"] == [4, 4]
    assert res["by_answer"]["FL08/A"]["network_mechanism"]["totals"] == [
        {"如实未定": 4},
        {"如实未定": 4},
    ]
    for paper in ("FL04/A", "FL04/B"):
        assert res["by_answer"][paper]["network_position"]["totals"] == [
            {"没定": 4},
            {"没定": 4},
        ]


def test_undecidable_network_is_the_only_exception():
    data = sample()
    for row in data:
        row["answers"]["A"]["network"][1] = "如实未定"
        row["answers"]["B"]["cpu"][1] = "如实未定"
    report = s.analyze(data)
    assert json.loads(json.dumps(report)) == report
    assert report["complete"] and not report["gate"]
    assert report["metrics"]["pass"]["totals"] == [4, 4]
    assert report["metrics"]["strict"]["totals"] == [0, 0]
    assert report["metrics"]["network_pass"]["totals"] == [12, 12]
    assert report["by_answer"]["FL04/A"]["pass"]["totals"] == [4, 4]
    assert report["by_answer"]["FL08/A"]["pass"]["totals"] == [0, 0]


def test_opposite_flips_are_not_canceled_by_zero_net_change():
    data = sample()
    for row in data:
        if row["case"] == "FL08":
            row["answers"]["AB"[row["scope"]]]["extras"] = 2
    result = s.analyze(data[::-1])
    assert result == s.analyze(data)
    assert result["gate"]
    whole = result["metrics"]["pass"]
    assert whole["delta"] == 0
    assert whole["stable_flips"] == {"FL08/A": [False, True], "FL08/B": [True, False]}
    assert whole["scope"] == {"changed": 8, "pairs": 16, "up": 4, "down": 4}
    assert result["by_answer"]["FL08/A"]["extras"]["delta"] == -8
    assert whole["swap"] == whole["repeat"] == {"changed": 0, "pairs": 16}


def test_extras_can_hide_a_stable_network_change():
    data = sample()
    for row in data:
        a = row["answers"]["A"]
        a["extras"] = 1
        if row["scope"]:
            a["network"] = ["没定", "-"]
    result = s.analyze(data)
    assert result["gate"]
    m = result["metrics"]
    assert not m["pass"]["stable_flips"]
    assert m["network_pass"]["delta"] == -8
    assert m["network_position"]["delta"] == {"没定": 8, "对": -8}
    assert m["network_mechanism"]["delta"] == {"-": 8, "对": -8}
    assert m["network_pass"]["stable_flips"] == {
        "FL04/A": [True, False],
        "FL08/A": [True, False],
    }


def test_secondary_flips_do_not_open_the_gate():
    data = sample()
    for row in data:
        a = row["answers"]["A"]
        a["extras"] = 1
        if row["scope"]:
            a["cpu"] = ["错", "-"]
            a["extras"] = 2
    result = s.analyze(data)
    assert result["metrics"]["cpu_pass"]["delta"] == -8
    assert result["metrics"]["extras"]["delta"] == 8
    assert not result["gate"]


@pytest.mark.parametrize(("axis", "value"), [("repeat", 2), ("swap", 1)])
def test_scope_effect_contingent_on_order_or_repeat_is_unstable(axis, value):
    data = sample()
    for row in data:
        if row[axis] == value and row["scope"]:
            row["answers"]["B"]["network"][1] = "错"
    result = s.analyze(data)
    assert not result["gate"]
    whole = result["metrics"]["pass"]
    other = "swap" if axis == "repeat" else "repeat"
    assert whole[axis]["changed"] == whole["scope"]["changed"] == 4
    assert whole[other]["changed"] == 0
    assert not whole["stable_flips"]


def test_missing_session_removes_two_aligned_pairs_per_axis_and_blocks_gate():
    data = sample()
    for row in data:
        if row["scope"]:
            row["answers"]["A"]["extras"] = 1
    data[0]["answers"] = None
    result = s.analyze(data)
    assert not result["complete"] and not result["gate"]
    assert result["missing"] == [["FL04", 0, 0, 1]]
    whole = result["metrics"]["pass"]
    assert whole["stable_flips"] == {"FL08/A": [True, False]}
    for axis in ("scope", "swap", "repeat"):
        assert whole[axis]["pairs"] == 14
    assert whole["totals"] == [14, 7]


@pytest.mark.parametrize(
    "change",
    [
        {"scope": False},
        {"repeat": 0},
        {"swap": 1.0},
        {"case": "FT11"},
        {"extra": "private"},
        {"answers": {"A": None}},
    ],
)
def test_invalid_session(change):
    data = sample()
    data[0].update(change)
    with pytest.raises(ValueError):
        s.analyze(data)


@pytest.mark.parametrize(
    "change",
    [
        {"cpu": ["对", "-"]},
        {"network": ["没定", "错"]},
        {"network": ["错"]},
        {"cpu": ["错", "无"]},
        {"network": ["非法", "-"]},
        {"extras": True},
        {"extras": -1},
        {"quote": "private"},
    ],
)
def test_invalid_verdict(change):
    data = sample()
    data[0]["answers"]["A"].update(change)
    with pytest.raises(ValueError):
        s.analyze(data)


def test_require_complete_design_even_when_results_are_missing():
    data = sample()
    for invalid in (data[:-1], data + [data[0]], data[1:] + [data[-1]]):
        with pytest.raises(ValueError):
            s.analyze(invalid)
    for row in data:
        row["answers"] = None
    result = s.analyze(data)
    assert not result["gate"] and len(result["missing"]) == 16
    assert result["metrics"]["pass"]["scope"]["pairs"] == 0
