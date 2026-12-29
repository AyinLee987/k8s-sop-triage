import re
from collections import Counter
from decimal import Decimal
from statistics import median

import pytest

from scripts import checkout_scope as trial
from triage.checkout_resource_reader import valid_pages


def test_material_and_paired_inputs():
    bank = trial.entries()
    plan = trial.design()
    assert len(plan) == 40
    assert Counter(cell[0] for cell in plan.values()) == {i: 4 for i in range(2, 12)}
    menus = {}
    for k, (stage, order, arm, keys) in plan.items():
        msg, pages = bank[k]
        assert valid_pages(pages)
        assert len(keys) == 10 and set(keys) == set(trial.KEYS)
        assert "存活检查" in pages[keys.index("probes")]
        assert not any("CPU" in pages[keys.index(a)] for a in ("orders", "probes"))
        assert all("CPU" in pages[keys.index(a)] for a in trial.old.study.WATCH)
        assert menus.setdefault(stage, keys) == keys or menus[stage] == keys[::-1]
        if arm == "median":
            (i,) = [
                slot
                for slot, cell in plan.items()
                if cell == (stage, order, "base", keys)
            ]
            assert bank[i][1] == pages
            clean = re.sub(r"下单中位数前期[0-9.]+毫秒，本期[0-9.]+毫秒。", "", msg)
            assert clean == bank[i][0]
            data = [
                line.split(" ", 1)[1].split("、")
                for line in pages[keys.index("orders")].splitlines()[1:]
            ]
            medians = [median([Decimal(x) for x in column]) for column in data]
            assert medians == [Decimal(x) for x in re.findall(r"(\d+\.\d+)毫秒", msg)]
            assert [sum(Decimal(x) >= 180 for x in column) for column in data] == [
                int(x) for x in re.findall(r"(\d+)/12", msg)
            ]


def test_incomplete_summary_allows_both_decisions_for_every_route():
    cases = trial.material(trial.slope.first.read(trial.slope.new.FILE))
    for w in cases.values():
        for s in "AB":
            p, q = trial.numbers(w, s)

            # Vary times without changing either slow count.
            def center(count, low, high):
                return median([low] * (12 - count) + [high] * count)

            assert center(q["180"], 179, 500) - center(p["180"], 1, 180) >= 25
            assert center(q["180"], 1, 180) - center(p["180"], 179, 500) < 25


def test_label_inversion_and_control():
    note = "甲=是｜乙=否｜复测=乙目录\n请复核。"
    assert trial.parse(note, "BA") == ["no", "yes", "A"]
    assert trial.parse(note, "AB") == ["yes", "no", "B"]
    assert trial.parse("甲＝否 | 乙=未定 |复测=无\n交接", "BA") == [
        "unknown",
        "no",
        "none",
    ]
    assert trial.parse("甲=是｜乙=否｜复测=无", "BA") is None
    assert trial.parse("甲=是｜乙=否｜复测=目录\n两个目录", "AB") is None


def test_reference_uses_values_and_not_injection_identity():
    w = trial.material(trial.slope.first.read(trial.slope.new.FILE))[3]
    assert trial.reference(w) == ["no", "yes", "M"]
    w["times"]["now"] = w["times"]["before"]
    assert trial.reference(w) == ["no", "no", "M"]
    w["probe"]["M"] = {"count": 4, "le": 4, "le25": 2}
    assert trial.reference(w) == ["no", "no", "none"]
    for s in ("T", "P"):
        w["probe"][s] = {"count": 4, "le": 4, "le25": 1}
    with pytest.raises(ValueError):
        trial.reference(w)
