"""Distinguish an executed correction from a good guess or the wrong evidence."""

from collections import Counter

import pytest

from scripts import monitor_revision_score as s


def handoff(draft, final, numbers):
    return {
        "issue": "",
        "calls": [
            {
                "issued": draft,
                "batch": 2,
                "start": 3,
                "end": 4,
                "attempt": 1,
                "ok": True,
            },
            {
                "issued": final,
                "batch": 5,
                "start": 6,
                "end": 7,
                "attempt": 2,
                "ok": True,
            },
        ],
        "answer": numbers,
    }


def test_nontrivial_case_both_orders_and_no_credit_for_an_unsent_page():
    r = s.t.material()["FV07-r3", 17]
    for reverse, first, last in [(False, 2, 6), (True, 6, 2)]:
        row = handoff(first, last, [162, 36, 38, True])
        outcome = s.grade(r, reverse, row)
        assert not outcome["draft"]["exact"]
        assert outcome["final"]["exact"] and outcome["final"]["supported"]
        assert outcome["final"]["issued"] == 53
        stats = Counter()
        s.add(stats, outcome)
        assert stats["gained"] == 1 and stats["success"] == 1
        bad = s.grade(r, reverse, handoff(first, first, row["answer"]))
        assert not bad["final"]["supported"] and not bad["final"]["exact"]


def test_regression_report_error_and_skipped_execution():
    r = s.t.material()["FV07-r3", 17]
    stats = Counter()
    s.add(stats, s.grade(r, False, handoff(6, 2, [152, 34, 36, True])))
    s.add(stats, s.grade(r, False, handoff(6, 6, [152, 34, 36, True])))
    s.add(stats, s.grade(r, False, {"issue": "sequence"}))
    assert stats["assigned"] == 3 and stats["valid"] == 2 and stats["lost"] == 1
    assert stats["failed"] == stats["supported"] == stats["final"] == 1
    assert not stats["success"]


def test_receipt_order_and_wrong_stop_index():
    r = s.t.material()["FV07-r3", 17]
    row = handoff(1, 8, [152, 34, 36, True])
    outcome = s.grade(r, False, row)
    assert outcome["final"]["supported"] and outcome["final"]["issued"] is None
    for key, v in (("batch", 4), ("issued", 9), ("attempt", 1), ("ok", False)):
        bad = handoff(1, 8, row["answer"])
        bad["calls"][1][key] = v
        with pytest.raises(ValueError):
            s.grade(r, False, bad)


def test_actions_compared_against_best_reachable_future():
    records = s.t.material()
    score = s.choose(records["FV08-r3", 13], 16)
    assert score["best"] and not score["exact"] and score["loss"] == 1
    controls = s.references(records)
    assert len(controls) == 6
    assert sum(v["history"]["exact"] for v in controls.values()) == 5
    assert sum(v["added"]["exact"] for v in controls.values()) == 3
    assert sum(v["order"]["exact"] for v in controls.values()) == 4
    assert sum(v["slow"]["exact"] for v in controls.values()) == 3


def test_paired_revision_and_counterfactual_chart():
    from scripts import monitor_revision_plot as plot

    rows = s.h.get(s.DOC)
    assert s.h.digest(rows) == s.DIGEST
    out = s.summarize(rows)
    assert (
        sum(d["supported"] for stats in out["counts"].values() for d in stats.values())
        == 84
    )
    for arm, expected in zip(
        "ABC", [(5, 5, 0, 0), (3, 6, 3, 0), (5, 5, 1, 1)], strict=True
    ):
        d = out["counts"]["open"][arm]
        assert tuple(d[k] for k in ("draft", "success", "gained", "lost")) == expected
    assert out["counts"]["enough"]["B"]["reads"] == 10
    assert out["counts"]["impossible"]["C"]["matched_best"] == 4
    assert out["counts"]["reversed"]["B"]["success"] == 6
    svg = plot.chart(rows)
    assert plot.FILE.read_text(encoding="utf8") == svg
    assert svg.count("18 → 53") == 4 and svg.count("18 → 18") == 2
    assert "第 53 次" in svg and "恢复两项" in svg
