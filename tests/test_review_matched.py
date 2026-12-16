"""Common-run comparison. Only synthetic review records and marks."""

import json
from itertools import product

import pytest
from test_review_pairs import inputs, save  # noqa: F401

from scripts import review_pairs as pairs
from triage.holmes_io import read_response


@pytest.mark.parametrize(
    "before,left,right", list(product((False, True), (False, True, None), (False, True, None)))
)
def test_disagreement_requires_both_judgments_on_the_same_source(before, left, right):
    row = {
        "original": "orig",
        "arms": {"a": {"code": "a", "state": "changed"}, "b": {"code": "b", "state": "changed"}},
    }
    grades = {"orig": before, "a": left, "b": right}
    for arm in row["arms"].values():
        arm["outcome"] = pairs._outcome(row, arm, grades)
    rows = {"id": row}
    forward = pairs._head_to_head(rows, "a", "b")
    reverse = pairs._head_to_head(rows, "b", "a")

    def checked(counts, a, b, expected):
        assert counts == {
            "both": int(expected and a and b),
            "left_only": int(expected and a and not b),
            "right_only": int(expected and b and not a),
            "neither": int(expected and not a and not b),
        }

    for view, first, second in ((forward, left, right), (reverse, right, left)):
        checked(view["paired"], first is not None, second is not None, True)
        for original in (True, False):
            group = "passed" if original else "failed"
            checked(
                view["after_pass"][group],
                first is True,
                second is True,
                original == before and left is not None and right is not None,
            )


def test_a_missing_third_arm_does_not_erase_two_arm_comparisons(inputs, tmp_path):  # noqa: F811
    src, batch, remote, _, tickets = inputs
    empty = tmp_path / "empty"
    empty.mkdir()
    for third in (False, True):
        folder = tmp_path / f"sheet{third}"
        out = tmp_path / f"results{third}"
        paths = {"targeted": remote}
        if third:
            paths["silent"] = empty
        pairs.prepare(batch, folder, source=src, reconciled=paths)
        key = read_response(folder / "private.json")
        grades = read_response(folder / "grades.json")
        for name, ticket in tickets.items():
            row = key["runs"][ticket]
            if row["original"] is None or name == "FL04-r1":
                continue
            grades["grades"][row["original"]] = name in ("FL01-r2", "FL02-r1")
            if row["arms"]["baseline"]["state"] == "changed":
                grades["grades"][row["arms"]["baseline"]["code"]] = name != "FL01-r2"
        save(folder / "marks.json", grades)
        result = pairs.score(folder, folder / "marks.json", out)
        detail = read_response(out / "matched.json")
        assert detail["batch"] == grades["batch"]
        assert detail["report_check"] == "verified" and detail["runs"] == 7
        assert result["arms"]["baseline"]["fixed"] == 2
        assert result["arms"]["targeted"]["fixed"] == 1
        assert result["arms"]["baseline"]["paired"] == 4
        assert result["arms"]["targeted"]["paired"] == 3
        assert len(detail["comparisons"]) == (3 if third else 1)
        pair = detail["comparisons"][0]
        assert (pair["left"], pair["right"]) == ("baseline", "targeted")
        assert pair["paired"] == {"both": 3, "left_only": 1, "right_only": 0, "neither": 3}
        assert pair["after_pass"] == {
            "passed": {"both": 1, "left_only": 0, "right_only": 1, "neither": 0},
            "failed": {"both": 1, "left_only": 0, "right_only": 0, "neither": 0},
        }
        common = detail["common"]
        assert common["paired"] == (0 if third else 3)
        for stats in common["arms"].values():
            assert stats["paired"] == stats["runs"] == common["paired"]
            assert stats["fixed"] == (0 if third else 1)
        if not third:
            assert common["arms"]["baseline"]["regressed"] == 1
            assert common["arms"]["targeted"]["regressed"] == 0
        assert all(token not in json.dumps(detail) for token in ("FL01", "private-prompt", *tickets.values()))


def test_single_arm_and_unjudged_reports_do_not_create_comparisons(inputs, tmp_path):  # noqa: F811
    src, batch, *_ = inputs
    sheet, out = tmp_path / "sheet", tmp_path / "out"
    pairs.prepare(batch, sheet, source=src)
    pairs.score(sheet, sheet / "grades.json", out)
    matched = read_response(out / "matched.json")
    assert not matched["comparisons"]
    assert matched["report_check"] == "no_grades"
    assert matched["common"]["paired"] == matched["common"]["arms"]["baseline"]["runs"] == 0
