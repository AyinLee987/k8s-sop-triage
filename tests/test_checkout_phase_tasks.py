"""Test leakage, repeatability and admissibility using hand-written intervals."""

from copy import deepcopy

import pytest

from scripts import checkout_phase_tasks as task


def sample(x=5, y=6):
    return {"pre": [x, x + 2], "post": [y, y + 2]}


@pytest.fixture
def cases():
    groups = {}
    for version, order in task.REFERENCE.items():
        sections = []
        for kind in order:
            rows = {s: sample() for s in "AB"}
            if kind in "LM":
                rows["A" if kind == "L" else "B"] = sample(150, 75)
            elif kind in "QT":
                rows = {s: sample(150, 150) for s in "AB"}
            elif kind == "E":
                rows = {s: sample(8, 205) for s in "AB"}
            sections.append(rows)
        groups[version] = sections
    return task.examples(groups)


def test_preflight_both_controls_and_all_slots(cases):
    assert task.precheck(cases) == {
        "windows": 14,
        "post_windows": [["R172", 2], ["R172", 4]],
        "ready": True,
        "directions": {"pre": 8, "open": 8, "post": 4},
    }
    plan = task.design(cases)
    assert len(plan) == 40 and plan == task.design(cases)
    for state in cases:
        pair = [item for item in plan.values() if item[0] == state]
        assert (
            sorted(v[2] for v in pair) == ["history", "peer"]
            and pair[0][1] == pair[1][1]
        )
        p, q = [task.pages(cases, x) for x in pair]
        assert p[1:] == q[1:]
        assert not any(
            k in str(p + q)
            for k in (*task.REFERENCE, "干预", "预期", "邮件入口", "注入")
        )
    for side in "AB":
        cases["R172", 4, side]["confirmation"] = sample(10, 205)
    assert not task.precheck(cases)["ready"]
    with pytest.raises(ValueError):
        task.design(cases)


def test_first_claim_only_uses_available_data(cases):
    key = ("R172", 2, "B")
    a, b = [(key, "BA", arm) for arm in task.ARMS]
    assert task.reference(cases, a) == ["open", "post", "post"]
    assert task.reference(cases, b) == ["post"] * 3
    before = task.pages(cases, a)
    cases[key]["history"] = sample(101, 8)
    cases[key]["confirmation"] = sample(945, 945)
    later = task.pages(cases, a)
    assert before[0] == later[0] and "101" in later[1] and "945" not in str(later)
    assert "甲路本次" in later[0] and "乙路本次" in later[0] and "此前" not in later[0]
    assert "甲路此前" in task.pages(cases, b)[0]
    assert task.reference(cases, (("R151", 6, "A"), "AB", "history")) == ["open"] * 3


def test_receipts_omit_future_data(cases):
    key = ("R169", 2, "A")
    cell = key, "AB", "peer"
    ts = [c * 16 for c in "abc"]
    phrase, replies = task.request(cases, cell, ts)
    assert ts[0] in phrase and ts[1] not in phrase and ts[2] not in phrase
    assert task.LAST in replies[-1]["text"] and task.LAST not in phrase
    assert not any(task.LAST in r["text"] for r in replies[:2])
    assert "甲路此前" not in phrase and "甲路此前" in replies[0]["text"]
    with pytest.raises(ValueError):
        task.request(cases, cell, ts[:2] + ts[:1])


def test_prefix_omits_scores_and_final(cases):
    records = {
        k: {
            "response": {
                "notes": ["第一份", "第二份", "第三份"],
                "checks": ["隐藏"],
                "final": "未知",
            }
        }
        for k in task.design(cases)
    }
    for n in [1, 2, 3]:
        old = deepcopy(records)
        p = task.prefix(cases, records, n)
        assert p == task.prefix(cases, old, n) and records == old
        assert all(len(row) == n for row in p["records"].values())
        assert not any(
            x in str(p) for x in ("隐藏", "未知", "peer", "R169", "confirmation")
        )
        assert ("第三份" in str(p)) == (n == 3)
    with pytest.raises(ValueError):
        task.prefix(cases, records, 0)


def test_integer_round_out_including_half_ns():
    assert task.outward({"pre": [999999.5, 1000000], "post": [1000000, 1000000.5]}) == {
        "pre": [0, 1],
        "post": [1, 2],
    }
