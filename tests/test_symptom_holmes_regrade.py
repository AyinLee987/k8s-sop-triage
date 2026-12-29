"""Validate grade sharing, including missing baselines and pilot versus formal splits."""

from scripts import symptom_holmes_regrade as g


def test_reuse_only_identical_submissions():
    _, _, marks = g.original()
    assert len(marks) == 102
    actions = g.cross.routes()
    assert g.design(actions, marks) == {}
    versions = {"x": {"O": [], "A": [3], "B": [3], "C": [2, 3]}}
    base = {("x", (), r): True for r in (1, 2)}
    assert len(g.design(versions, base)) == 4


def test_missing_evaluation_is_reported():
    actions = {s: {key: [] for key in g.symptom.ARMS} for s in ("x", "y")}
    actions["x"]["Q2"] = [2]
    a = {"success": True, "strict": False, "extra": 0}
    marks = {("x", (), 1): a, ("x", (2,), 1): None, ("y", (), 1): a}
    row = g.paired(actions, marks, {"x", "y"}, 1)
    assert row["vs_original"]["Q2"]["success"]["missing"] == ["x"]
    assert row["contrasts"]["Q2-C2"]["strict"]["n"] == 1


def test_original_counts_are_from_the_same_judge_protocol():
    out = g.check()
    for p, base, n in (("formal", 13, 24), ("pilot", 9, 18)):
        for v in out["per_read"][p]:
            rec = v["vs_original"]["O"]["success"]
            assert rec["base"] == rec["now"] == base
            assert rec["n"] == n
