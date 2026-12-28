import pytest

from scripts import alert_scope_trial as trial


def test_opening_is_fixed_and_does_not_use_later_messages():
    data = trial.screens()
    assert [n for _, n in data.values()] == [289, 0, 0, 12, 141, 0, 40]
    for case, (page, floor) in data.items():
        raw, regular, numeric = [trial.prompt(page, floor, a) for a in "ABC"]
        assert regular == raw + "\n" + trial.GENERIC
        assert numeric.rsplit("\n", 1)[0] == raw
        assert ("下限为零" in numeric) == (floor == 0)
        if floor:
            assert f"至少 {floor} 笔" in numeric
        for msg in raw, regular, numeric:
            assert case not in msg and "BoutiqueCheckoutSlow" not in msg
            assert msg.count("监控看到的用户侧情况：") == 1
            assert "演练" not in msg and "只读查询" in msg
            trial.session.safe(msg)


def test_blind_ledger_reproduces_all_cells():
    ledger = trial.read_ledger()
    totals = list(trial.summarize(ledger))
    assert len(ledger) == 21
    assert len(totals) == 13
    for i in (0, 6):
        n = 4 if not i else 3
        assert all(
            0 <= t["both"] <= min(t["S"], t["E"]) <= n == t["n"]
            for t in totals[i : i + 3]
        )
        for t in totals[i + 3 : i + 6]:
            assert sum(len(t[k]) for k in ("gain", "loss", "kept", "missed")) == n


@pytest.mark.parametrize(
    "change",
    ["id", "case", "floor", "arm", "reviewer1", "reviewer2", "missing", "swap"],
)
def test_reject_invalid_annotation_or_binding(change):
    ledger = trial.read_ledger()
    if change == "missing":
        ledger.pop()
    elif change == "swap":
        ledger[3], ledger[4] = ledger[4], ledger[3]
    else:
        ledger[0][change] = "?"
    with pytest.raises(ValueError):
        trial.score(ledger)


def test_crossed_disagreement_is_not_counted_as_joint_coverage():
    ledger = trial.read_ledger()
    for r in ledger:
        r["reviewer1"], r["reviewer2"] = "100100", "010100"
    ratings = trial.score(ledger)
    assert all(
        positive == {"T"} and differences == {"S", "E"}
        for positive, differences in ratings.values()
    )
