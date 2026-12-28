"""Evidence-specific handoff rules, exact localization and the gated second repeat."""


import pytest

from scripts import catalog_majority as task


def correct_rows():
    rows = []
    for i, job in enumerate(task.plan(1) + task.plan(2)):
        a, b, _ = task.reference(job)
        rows.append(
            {
                **job,
                "first": a,
                "second": b,
                "review": b,
                "stage": 0,
                "marked": "--",
                "tokens": 100,
                "cached": 60,
                "output": 11,
                "seconds": 4,
                "digest": f"{i:064x}",
            }
        )
    return rows


@pytest.mark.parametrize("rep", [1, 2])
def test_hidden_condition(rep):
    for m in ("ListProducts", "GetProduct"):
        jobs = [j for j in task.plan(rep) if j["method"] == m]
        assert {j["arm"] for j in jobs} == set(task.ARMS)
        pages = [task.show(j, ["a" * 16, "b" * 16]) for j in jobs]
        assert len({text for text, _ in pages}) == 1
        assert len({p[0]["text"] for _, p in pages}) == 3
        for j, (prompt, replies) in zip(jobs, pages, strict=True):
            assert "b" * 16 not in prompt and task.REVIEW not in prompt
            assert "b" * 16 in replies[0]["text"] and replies[1]["text"] == task.REVIEW
            assert sum(line[:1].isdigit() for line in prompt.splitlines()) == 42
            a, b, t = task.reference(j)
            assert a == "??"
            assert t == ("YY" if m == "ListProducts" else "NY")
            assert b == {"repeat": "??", "hist": t[0] + "?", "pairs": t}[j["arm"]]


def test_truth_is_not_a_substitute_for_evidence():
    out = task.grade("YN", "??", "YY")
    assert out["premature"] == 2 and out["lucky"] == out["contrary"] == 1
    assert task.grade("??", "Y?", "YY")["unneeded_query"] == 1
    assert task.grade("YN", "NY", "NY")["reversed"] == 2


@pytest.mark.parametrize(
    "first,second,expected",
    [
        ("??", "Y?", (0, "--")),
        ("NY", "Y?", (1, "NY")),
        ("??", "NN", (2, "NN")),
        ("??", "??", (2, "?-")),
        ("N?", "?Y", (1, "N-")),
    ],
)
def test_earliest_wrong_axis(first, second, expected):
    assert task.early((first, second), ("??", "Y?")) == expected


def test_no_evidence_change_for_revision():
    c = task.change("NN", "Y?", "Y?", "Y?")
    assert c["fixed"] == 2 and not c["resolved"]
    c = task.change("??", "Y?", "??", "Y?")
    assert c["resolved"] == 1 and not c["fixed"]
    assert task.change("Y?", "YY", "Y?", "Y?")["regression"] == 1
    assert task.change("??", "??", "??", "Y?")["missed_new"] == 1


def test_repetition_rule_is_not_based_on_unnecessary_search_or_review():
    rows = correct_rows()
    row = next(r for r in rows[:6] if r["arm"] == "pairs")
    row.update(second="??", stage=2, marked="??", review="NN")
    assert not task.expand(rows[:6])
    assert task.evaluate(rows[:6])["pairs"]["localized"] == 1
    with pytest.raises(ValueError):
        task.evaluate(rows)
    row.update(first="Y?")
    assert task.expand(rows[:6])
    with pytest.raises(ValueError):
        task.evaluate(rows[:6])
    assert task.evaluate(rows)["pairs"]["localized"] == 0
    row.update(stage=1, marked="Y-")
    assert task.evaluate(rows)["pairs"]["localized"] == 1


@pytest.mark.parametrize(
    "change",
    [
        {"stage": True},
        {"marked": "Y"},
        {"rep": 2},
        {"output": -1},
        {"first": "-?"},
        {"second": "Unclear"},
        {"digest": "x" * 64},
        {"cached": 102},
    ],
)
def test_ledger(change):
    rows = correct_rows()[:6]
    rows[0].update(change)
    with pytest.raises(ValueError):
        task.evaluate(rows)


def test_invalid_missing_duplicate():
    rows = correct_rows()[:6]
    rows[1]["digest"] = rows[0]["digest"]
    with pytest.raises(ValueError):
        task.evaluate(rows)
    rows[1].update(task.encode(None))
    assert task.evaluate(rows)[rows[1]["arm"]]["invalid"] == 1
    rows[1]["review"] = "YN"
    with pytest.raises(ValueError):
        task.evaluate(rows)


def test_wrong_original_values_and_spurious_flags():
    rows = correct_rows()
    rows[0].update(first="NY", stage=1, marked="N-")
    rows[1].update(stage=2, marked="Y-")
    stats = task.evaluate(rows)
    assert stats[rows[0]["arm"]]["localized"] == 0
    assert stats[rows[1]["arm"]]["false_alarm"] == 1
