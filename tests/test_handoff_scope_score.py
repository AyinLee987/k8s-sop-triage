"""Scoring remains conservative under missing or unresolved earlier lines."""

import pytest

from scripts import handoff_scope_score as s


def test_unknown_before_and_after():
    earlier = s.decision({2: None, 3: True}, [3])
    assert earlier["known"] and earlier["full"] is None and earlier["first"] is None
    later = s.decision({2: True, 3: None}, [2, 3])
    assert later["first"] and later["pending"] == 1 and later["full"] is None
    assert s.decision({2: None}, [])["known"] is None
    assert s.decision({}, [])["known"]


def test_first_can_be_right_while_decision_is_wrong():
    loss = s.decision({2: True, 3: False}, [2, 3])
    assert loss["first"] and not loss["known"] and loss["lost"] == 1
    incomplete = s.decision({2: True, 3: True}, [2])
    assert incomplete["first"] and not incomplete["full"] and incomplete["moved"] == 1
    preserve = s.decision({2: False, 3: True}, [3])
    assert preserve["first"] and preserve["full"] and preserve["target"] == 3


def test_locked_archive_vs_trivial_actions():
    t, groups = s.labels()
    for name, keys in (("old", groups["old"]), ("new", groups["new"])):
        none = s.count(keys, {k: s.decision(v, []) for k, v in t.items()})
        all_rows = s.count(keys, {k: s.decision(v, list(v)) for k, v in t.items()})
        if name == "old":
            assert all_rows["first"] == [10, 11] and all_rows["no_error"] == [0, 11]
            assert [all_rows[k] for k in ("moved", "lost", "pending")] == [17, 14, 12]
            assert none["known"] == all_rows["known"] == [13, 27]
            assert none["full"] == [11, 22] and all_rows["full"] == [10, 22]
        else:
            assert none["known"] == [2, 4] and all_rows["known"] == [4, 4]


def test_failed_not_treated_as_protecting_real_cause():
    t = {2: False}
    failed = {"s": s.decision(t, None)}
    retained = {"s": s.decision(t, [])}
    r = s.count(["s"], failed)
    assert r["known"] == [0, 1] and r["no_error"] == [0, 1]
    assert r["invalid"] == r["unread"] == 1 and r["lost"] == 0
    paired = s.compare({"s"}, failed, retained, "known")
    assert paired["invalid"] == ["s"] and not paired["gain"]


@pytest.mark.parametrize(
    "first,quote",
    [
        (3, [2, "cause", 0, 2]),
        (True, [2, "cause", 0, 2]),
        (2, [2, "cause", 0, 1]),
        (2, [2, "bad", 0, 3]),
        (2, [2, "explains", -2, 4]),
        (1, [1, "cause", 0, 3]),
    ],
)
def test_corrupt_reference(first, quote):
    with pytest.raises(ValueError):
        s.decode({2: False, 3: None}, {"first": first, "quotes": [quote]})


def test_agrees_with_public_pair_table_and_plot():
    from scripts import handoff_scope_plot as fig

    result = s.check()
    assert result["cost"]["valid"] == 289
    assert fig.chart(s.h.get(s.DOC)) == fig.FILE.read_text(encoding="utf8")
    for read, known, pair_invalid in zip(
        result["reads"], ([17, 13, 24, 19], [20, 14, 22, 19]), (2, 1), strict=True
    ):
        old = read["totals"]["old"]
        assert [old[a]["known"][0] for a in s.trial.ARMS] == known
        assert old["S"]["first"] == [11, 11] and old["S"]["lost"] == 1
        assert old["F"]["lost"] == 9
        pair = read["paired"]["old"]["S-SF"]["known"]
        assert (
            pair["gain"] == []
            and len(pair["regression"]) == 4
            and len(pair["invalid"]) == pair_invalid
        )
