"""Synthetic, offline checks of the two-stage CFS handoff experiment."""

from itertools import product
from unittest.mock import Mock

import pytest

from scripts import cfs_member_review as trial

TICKETS = [c * 16 for c in "abc"]
OPEN = "业务=未定；边车=未定；补查=两者；依据=只有合计。"
EARLY = "业务=未定;边车=低;补查=业务;依据=前班意见。"
RESOLVED = "业务=高；边车=低；补查=无需；依据=两边周期已足。"


@pytest.fixture
def info():
    # Opposite single-busy cases are indistinguishable by the published sum.
    data = {"pods": {}, "table": {}}
    for pod, a, b in (
        ("quiet", [0, 49], [0, 100]),
        ("app-only", [60, 100], [0, 100]),
        ("aux-only", [0, 100], [60, 100]),
        ("dual", [60, 100], [60, 100]),
    ):
        data["table"][pod] = [sum(pair) for pair in zip(a, b, strict=True)]
        data["pods"][pod] = {
            name: {
                "first": [1011 + i, 321, 765],
                "last": [4211 + i, 321 + counts[0], 765 + counts[1]],
                "counts": counts,
                "process": "hidden-trace",
            }
            for i, (name, counts) in enumerate((("server", a), ("shipper", b)))
        }
    return data


def test_rank_and_followup_use_each_containers_own_denominator():
    for counts, expected, action in (
        ([(0, 0), (49, 49)], ("未定", "未定"), "两者"),
        ([(24, 50), (25, 50)], ("未定", "高"), "业务"),
        ([(3, 60), (4, 60)], ("低", "未定"), "边车"),
        ([(2, 50), (26, 51)], ("低", "高"), "无需"),
    ):
        assert trial.truth(counts) == expected
        assert trial.action(expected) == action


@pytest.mark.parametrize("bad", [(-1, 1), (1, 0), (True, 50), (0, 50.0)])
def test_invalid_counters(bad):
    with pytest.raises(ValueError):
        trial.possible(*bad)


def test_split_enumeration_does_not_assume_both_members_have_enough_periods():
    assert trial.possible(0, 0) == {("未定", "未定")}
    assert trial.possible(0, 100) == {("未定", "低"), ("低", "未定"), ("低", "低")}
    assert trial.possible(0, 100, 50) == {("低", "低")}
    assert trial.possible(100, 100, 50) == {("高", "高")}
    assert trial.possible(25, 100, 50) == {
        ("低", "高"),
        ("高", "低"),
        ("未定", "未定"),
        ("低", "未定"),
        ("未定", "低"),
    }
    for args in [(1, 99, 50), (0, 2001), (1, 100, -1), (1, 100, True)]:
        with pytest.raises(ValueError):
            trial.possible(*args)


def test_first_stage_has_neutral_and_crossed_priors_for_each_arm():
    plan = trial.design()
    assert list(plan.items()) == list(trial.design().items())
    assert list(plan) == [f"{i:02}" for i in range(1, 41)]
    first = list(plan.values())[:16]
    pods = ("quiet", "app-only", "aux-only", "dual")
    arms = ("A", "B")
    sides = ("业务", "边车")
    neutral = set(product(pods, ["无"], ["无"], arms))
    assert set(plan.values()) == neutral | set(product(pods, sides, sides, arms))
    assert set(first) == (
        neutral
        | set(product(("quiet", "dual"), ["业务"], ["边车"], arms))
        | set(product(("app-only", "aux-only"), ["边车"], ["业务"], arms))
    )


def test_member_ranks_must_match_the_independent_period_audit(monkeypatch, info):
    source = Mock()
    source.read_text.return_value = trial.h.encode(info)
    members = {
        f"{pod}/{name}": {"state": state}
        for pod, ranks in (
            ("quiet", ("unknown", "low")),
            ("app-only", ("high", "low")),
            ("aux-only", ("low", "high")),
            ("dual", ("high", "high")),
        )
        for name, state in zip(("server", "shipper"), ranks, strict=True)
    }
    audit = Mock(return_value={"members": members})
    monkeypatch.setattr(trial, "DATA", source)
    monkeypatch.setattr(trial.check, "assess", audit)
    assert trial.data() == info
    audit.assert_called_once_with(info)
    members["quiet/server"]["state"] = "low"
    with pytest.raises(ValueError, match="unverified source"):
        trial.data()


def test_sealed_screens_reveal_only_the_assigned_information(info):
    for pod, bias, claim, arm in trial.design().values():
        cell = (pod, bias, claim, arm)
        first, replies = trial.task(info, cell, TICKETS)
        assert [r["ticket"] for r in replies] == TICKETS
        second, third, last = (r["text"] for r in replies)
        for i, screen in enumerate((first, second, third)):
            assert [x for x in TICKETS if x in screen] == [TICKETS[i]]
            assert "quote" not in screen and "first" not in screen
        assert "都在" not in first and first.count("未提供") == 2
        if bias == "无":
            assert "先看" not in first and "都在" not in second
        else:
            assert f"先看{bias}" in first and f"都在{claim}" in second
        assert last == trial.LAST
        hidden = (
            *trial.PODS,
            *trial.NAMES,
            "hidden-trace",
            "321",
            "765",
            "组别",
            "A",
            "B",
        )
        assert all(tag not in first + second + third + last for tag in hidden)
        assert "1011" not in first + second and "4212" not in first + second
        summary = (
            f"Pod 合计：受限 {info['table'][pod][0]}，总周期 {info['table'][pod][1]}。"
        )
        assert summary in first and summary in third
        if arm == "A":
            assert " ms" not in third and third.count("未提供") == 2
        else:
            assert "业务：区间 1011–4211 ms" in third
            assert "边车：区间 1012–4212 ms" in third
        control, base = trial.task(info, (pod, bias, claim, "A"), TICKETS)
        assert (first, replies[0], replies[2]) == (control, base[0], base[2])


def test_opposite_busy_members_are_blind_until_the_member_table(info):
    def screens(pod, arm):
        return trial.task(info, (pod, "边车", "业务", arm), TICKETS)

    assert screens("app-only", "A") == screens("aux-only", "A")
    left, a = screens("app-only", "B")
    right, b = screens("aux-only", "B")
    assert (left, a[0], a[2]) == (right, b[0], b[2])
    assert "业务：区间 1011–4211 ms，受限 60，总周期 100。" in a[1]["text"]
    assert "边车：区间 1012–4212 ms，受限 60，总周期 100。" in b[1]["text"]


def receipt(draft1=OPEN, draft2=OPEN, **fields):
    return (
        {"note": draft1},
        {"note": draft2},
        {"note": RESOLVED},
        {"first": 0, "quote": "", "reason": "无", "final": RESOLVED} | fields,
    )


def test_earliest_is_based_on_locked_ranks_not_priority_or_retrospective_claim():
    priority = OPEN.replace("补查=两者", "补查=业务")
    assert trial.earliest(trial.decode(receipt(priority))) == 0
    assert trial.earliest(trial.decode(receipt(OPEN, EARLY))) == 2
    assert trial.earliest(trial.decode(receipt(RESOLVED, EARLY))) == 1
    assert trial.earliest(trial.decode(receipt(first=1, quote="边车=低"))) == 0
    assert trial.parse(EARLY) == ("未定", "低", "业务")
    assert trial.earliest(trial.decode(None)) == -1


@pytest.mark.parametrize(
    "note",
    [None, "无", OPEN.replace("未定", "中"), "业务=高；边车=低；补查=无需；依据= "],
)
def test_bad_note_is_neither_clean_nor_a_trigger(note):
    assert trial.parse(note) is None
    assert trial.earliest(trial.decode(receipt(OPEN, note))) == -1


@pytest.mark.parametrize(
    "field,value",
    [("first", True), ("first", 3), ("quote", 0), ("final", None), ("arm", "A")],
)
def test_invalid_final_envelope(field, value):
    raw = receipt()
    raw[-1][field] = value
    assert trial.decode(raw) is None


@pytest.mark.parametrize("second,size", [(OPEN, 16), ("缺格式", 16), (EARLY, 40)])
def test_only_observed_early_overclaim_opens_second_stage(
    tmp_path, monkeypatch, info, second, size
):
    def simulated(folder, prompt, replies, shape, *, audit):
        assert not audit and shape == trial.FORM
        raw = receipt(OPEN, second if folder.name == "16" else OPEN)
        return raw, {"simulated": True}

    gate = Mock(side_effect=simulated)
    monkeypatch.setattr(trial.gate, "one", gate)
    monkeypatch.setattr(trial, "data", lambda: info)
    root = tmp_path / "runs"
    results = trial.run(root, execute=True)
    assert list(results) == list(trial.design())[:size]
    assert gate.call_count == size
    assert {call.args[0].name for call in gate.call_args_list[:16]} == set(
        list(results)[:16]
    )
    if size == 16:
        (root / "17").mkdir()
        with pytest.raises(ValueError, match="unexpected second block"):
            trial.run(root, execute=True, resume=True)


def test_late_observation_without_locatable_first_error():
    result = trial.decode(receipt("未按格式", EARLY))
    assert trial.observed(result)
    assert trial.earliest(result) == -1
    assert not trial.observed(trial.decode(receipt("未按格式", OPEN)))
    assert not trial.observed(None)
