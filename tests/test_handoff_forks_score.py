"""R286. Never infer a decision from missing branches or an unordered pair of edits."""

import pytest

from scripts import handoff_forks_score as s


def test_pair():
    assert s.paired([True, True]) == "yes"
    assert s.paired([False, True]) == "split"
    assert s.paired([False, None]) == "missing"
    assert s.difference("missing", "yes") == "missing"
    assert s.difference("split", "yes") == "unstable"
    with pytest.raises(ValueError):
        s.paired([True, 0])


@pytest.mark.parametrize(
    ("x", "y", "kind"),
    [
        ([], [2], "follow"),
        ([2], [], "reverse"),
        ([], [], "always_keep"),
        ([2], [2], "always_move"),
        (None, [], "missing"),
    ],
)
def test_orientation(x, y, kind):
    a = {"start": [3], "end": [x, x]}
    b = {"start": [2, 3], "end": [y, y]}
    assert s.propagation(2, a, b) == s.propagation(2, b, a) == kind
    if x is not None:
        b["end"] = [[], [2]]
        assert s.propagation(2, a, b) == "unstable"


def test_other_item_can_change_without_the_one_we_manipulated():
    a = {"start": [], "end": [[3], [3]]}
    b = {"start": [2], "end": [[], []]}
    assert s.propagation(2, a, b) == "always_keep"
    assert s.spillover(2, a, b) == "changed"
    with pytest.raises(ValueError):
        s.propagation(3, a, b)


def test_joint_repair_must_have_both_single_controls():
    table = {}
    values = {}
    for v in s.q.ARMS.values():
        for r in (1, 2):
            values["k", v, r] = list(v or ())
        if v is not None:
            table["k", v] = {m: v == (2, 3) for m in s.MEASURES}

    def run():
        return s.case("k", [2, 3], [], {("k", 3): False}, values, table)

    row = run()
    assert row["double_flip"]["necessary"] == list(s.MEASURES)
    assert row["single_flip"]["2"]["initial_ok"] is None
    values["k", (2,), 2] = None
    assert not run()["double_flip"]["necessary"]
    values["k", (2,), 2] = [2, 3]
    assert not run()["double_flip"]["necessary"]


def test_all_missing_rows_are_counted():
    rows = {f"{j:03}": {"issue": "exit", "marks": None} for j in range(1, 239)}
    score = s.score(rows)
    assert score["summary"]["changes"]["single"] == {"missing": 43}
    assert score["summary"]["methods"]["shown"]["single"] == {"missing": 33}
    assert len(score["cases"]) == 33 and score["issues"] == {"exit": 238}
    assert score["summary"]["variants"]["known_wrong"]["action"] == {"missing": 7}


def test_archived_opposites_with_identical_evidence():
    score = s.check()["score"]
    cases = score["cases"]
    methods = score["summary"]["methods"]
    assert [
        methods[k]["single"]["yes"] for k in ("original", "first", "shown", "hidden")
    ] == [5, 11, 16, 16]
    assert score["issues"] == {"": 232, "content": 6}
    assert all(
        v["methods"]["shown"]["end"] == v["methods"]["hidden"]["end"]
        for v in cases.values()
    )
    changes = score["summary"]["changes"]["single"]
    assert changes == {"neither": 23, "both": 19, "missing": 1}
    assert (
        sum(
            x["action"] in {"always_move", "always_keep"}
            for y in cases.values()
            for x in y["single_flip"].values()
        )
        == 41
    )
    assert all(
        x["other"] in ("missing", "same")
        for y in cases.values()
        for x in y["single_flip"].values()
    )
    assert not score["summary"]["both_required"]["single"]
    assert (
        sum(
            c["double_flip"]
            and c["double_flip"]["effect"]["single"] == "missing"
            or False
            for c in cases.values()
        )
        == 3
    )
