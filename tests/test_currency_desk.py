from copy import deepcopy

import pytest

from experiments.business import currency_desk as desk
from triage.holmes_io import parse_object
from triage.sop_trial_gate import review


def fixture():
    return parse_object(desk.SAMPLE.read_bytes())


def test_matching_and_preparation(tmp_path):
    out = tmp_path / "desk"
    desk.prepare(out)
    with pytest.raises(FileExistsError):
        desk.prepare(out)
    assert len(list(out.iterdir())) == 20
    rows = desk.cases()
    for i, r in enumerate(rows):
        a, b = [desk.materials(i, arm, r) for arm in desk.ARMS]
        assert sorted(desk.menu(i).values()) == sorted(desk.ACTIONS)
        assert set(a) == set(b) == {"start", "review", "a", "c", "d", "e", "0"}
        assert {k for k in a if a[k] != b[k]} == {"start", "review"}
        for k, note in (("start", desk._PLAN), ("review", desk._FINISH)):
            assert b[k].replace(note + "\n\n", "") == a[k]
        for arm, m in zip(desk.ARMS, (a, b), strict=True):
            (key,) = [k for k, v in desk.assignment().items() if v == (i, arm)]
            assert all((out / str(key) / (k + ".txt")).read_text(encoding="utf8") == v for k, v in m.items())
            assert not any(name in m["start"] for name in ("plain", "guided", "block", "relay", "queue"))
            altered = deepcopy(r)
            altered.update(mode="invalid", ticks=999)
            altered["baseline"]["max"] = 777
            assert m == desk.materials(i, arm, altered)


def test_reference_and_budget():
    rows = desk.cases()
    assert [desk.compatible(r, desk.ACTIONS) for r in rows] == [
        "B",
        "B",
        "B",
        "Q",
        "Q",
        "R",
        "R",
        "H",
        "B",
        "QR",
    ]
    assert desk.compatible(rows[0], ["outcome", "method"]) == "BQR"
    assert desk.compatible(rows[0], ["check"]) == "BQ"
    assert desk.compatible(rows[9], ["check"]) == "BQR"
    assert desk.compatible(rows[9], ["history"]) == "QR"
    assert desk.compatible(rows[5], ["check"]) == "R"
    assert desk.decision(7, rows[7], ["0", "0"], "H")["resolved"]
    assert desk.decision(0, rows[0], ["0"], "B")["lucky"]
    assert desk.decision(0, rows[0], ["0"], "Q")["missed"]
    check = next(k for k, v in desk.menu(0).items() if v == "check")
    held = desk.decision(0, rows[0], [check], "QB")
    assert held["adequate"] and not held["resolved"] and not held["unsupported"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("id", True),
        ("id", 0),
        ("extra", "x"),
        ("material", "x"),
        ("actions", ["0"]),
        ("actions", ["a", "a"]),
        ("actions", ["0", "b"]),
        ("actions", ["a", []]),
        ("kept", ["", "B"]),
        ("kept", ["RR", "Q"]),
        ("kept", ["Q", 1]),
        ("kept", ["R", "Q "]),
        ("kept", ["A", "Q"]),
    ],
)
def test_corrupt_run(field, value):
    data = fixture()
    data["runs"][0][field] = value
    with pytest.raises(ValueError):
        desk.project(data)


def test_integrity_and_replay():
    data = fixture()
    for corrupted in (
        dict(data, model="changed"),
        dict(data, effort="changed"),
        dict(data, runs=data["runs"][:-1]),
        dict(data, runs=data["runs"][1:] + [data["runs"][1]]),
    ):
        with pytest.raises(ValueError):
            desk.project(corrupted)
    s = desk.summarize(data)
    for arm, expected in zip(desk.ARMS, [(2, 5, 4, 1, 18), (3, 4, 4, 3, 19)], strict=True):
        a = s["scores"][arm]
        assert (
            a["first"]["resolved"],
            a["final"]["resolved"],
            a["gain"],
            a["loss"],
            a["final"]["queries"],
        ) == expected
        assert a["final"]["missed"] == a["first"]["missed"] == 0
        assert a["final"]["reachable"] == 10
    assert s["gate"]["hold"] == ["source_not_improved", "regression", "no_transfer_gain"]
    assert s["sensitivity_ignore_archive"] == {
        "plain": {"exact": 8, "excluded": 2},
        "guided": {"exact": 7, "excluded": 2},
    }


def test_review_requires_both_improvements_and_no_harm():
    good = (False, True)
    harm = (True, False)
    base = {"s": good}
    assert review(base, {"a": good, "b": (True, True)})["eligible_for_review"]
    assert review(base, {"a": (True, True)})["hold"] == ["no_transfer_gain"]
    assert review({"s": (False, False)}, {"a": good})["hold"] == ["source_not_improved"]
    assert review(base, {"a": good, "b": good, "c": harm})["hold"] == ["regression"]
    assert not review({"a": good, "b": good, "c": harm}, {"d": good})["eligible_for_review"]
    for bad in (base, {}, {"a": (1, False)}, {"a": [True, False]}, {" ": good}):
        with pytest.raises(ValueError):
            review(base, bad)
