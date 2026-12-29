"""Never turn arm-specific drafts, a missing reply or a guessed correct number into a win."""

import pytest

from scripts import monitor_branch_score as score


def case():
    return score.t.first_gap.cohort()[1]["FL03-r2"]


def row(*calls, answer=None):
    return {
        "issue": "",
        "calls": [
            {
                "issued": j,
                "ok": True,
                "attempt": i,
                "batch": 3 * i,
                "start": 3 * i,
                "end": 3 * i + 2,
            }
            for i, j in enumerate(calls, 1)
        ],
        "answer": answer if answer is not None else [102, 0, 0, False],
    }


def test_draft_wrong_second_and_reviewer_repair_use_the_same_first():
    result = score.grade(
        case(),
        row(2, 1),
        {"A": row(1, answer=[120, 0, 0, False]), "B": row(3, answer=[121, 0, 3, True])},
    )
    assert result["draft"]["issued"] == [15, 11] == result["A"]["issued"]
    assert result["draft"]["lost"] == 2 and result["draft"]["reported"] is None
    assert result["B"]["issued"] == [15, 30] and result["B"]["success"]
    groups = score.aggregate({"c": result})
    assert groups["B"]["gain"] == groups["A"]["lost_second"] == 1
    assert groups["B"]["lost_second"] == groups["A"]["gain"] == 0


def test_first_action_cannot_be_repaired_by_the_last():
    result = score.grade(case(), row(4, 1), {"A": row(2), "B": row(3)})
    assert not result["can_finish"] and not result["blocked"]
    assert result["draft"]["lost"] == result["A"]["lost"] == result["B"]["lost"] == 1


def test_correct_last_action_and_wrong_answer():
    result = score.grade(case(), row(2, 1), {"A": row(3), "B": row(2)})
    assert result["A"]["exact"] and not result["A"]["success"]
    assert result["B"]["issue"] == "illegal"
    groups = score.aggregate({"c": result})
    assert groups["A"]["success"] == 0 and groups["A"]["misreported"] == 1
    assert groups["B"]["assigned"] == groups["B"]["failed"] == 1


def test_early_stop_cannot_be_undone_and_timeouts_remain_in_denominator():
    item = score.grade(case(), row(6, 6), {"A": row(6), "B": row(1)})
    assert item["A"]["issued"] == [] and item["A"]["lost"] == 1
    assert item["B"]["issue"] == "illegal"
    failed = score.grade(case(), {"issue": "timeout"}, {})
    totals = score.aggregate({"a": item, "b": failed})
    assert all(v["assigned"] == 2 for v in totals.values())
    assert totals["A"]["failed"] == 1 and totals["B"]["failed"] == 2


def test_parallel_draft_is_invalid():
    proposal = row(2, 1)
    proposal["calls"][1]["batch"] = 5
    with pytest.raises(ValueError):
        score.grade(case(), proposal, {"A": row(1), "B": row(3)})


def test_public_sessions_share_one_draft_and_both_leave_the_gap():
    data = score.h.get(score.DOC)
    assert score.h.digest(data) == score.DIGEST
    out = score.summarize(data)
    assert out["phase"] == "first"
    assert out["usage"]["completed"] == 18 and out["usage"]["calls"] == 24
    assert all(r["first_reported"] for r in out["cases"].values())
    for arm in ("draft", "A", "B"):
        row = out["totals"][arm]
        assert row["assigned"] == 6 and row["success"] == 4
        assert row["lost_first"] == 0 and row["lost_second"] == 1
        assert row["gain"] == row["regression"] == row["misreported"] == 0
    gap = out["cases"]["FL03-r2"]
    assert gap["draft"]["issued"] == gap["A"]["issued"] == [15, 11]
    assert gap["B"]["issued"] == [15, 31]
    assert gap["B"]["lost"] == 2 and not gap["blocked"]
    assert out["cases"]["FL03-r3"]["blocked"]
