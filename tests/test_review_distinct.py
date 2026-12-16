"""Differences between displayed reports in synthetic, locally prepared blind sheets."""

import json

import pytest
from test_claim_focus_guards import _answer
from test_review_pairs import inputs  # noqa: F401
from test_review_scope_trial import _case
from test_trajectory_draft import load, prepare_one, save

from scripts import review_pairs as pairs
from scripts import trajectory_review as review
from triage import claim_focus


def _bins(*, both=0, left=0, right=0, neither=0):
    return {"both": both, "left_only": left, "right_only": right, "neither": neither}


def _subset(runs=0, paired=None, *, passed=None, failed=None):
    return {
        "runs": runs,
        "paired": paired or _bins(),
        "after_pass": {"passed": passed or _bins(), "failed": failed or _bins()},
    }


def _comparison(detail, left, right):
    (pair,) = (c for c in detail["comparisons"] if (c["left"], c["right"]) == (left, right))
    distinct = pair["different"]["runs"]
    assert pair["same_original"] + pair["same_revision"] + pair["unavailable"] + distinct == detail["runs"]
    assert sum(pair[k]["runs"] for k in ("left_changed", "right_changed", "both_changed")) == distinct
    return pair


def test_shared_reports_are_not_separate_interventions(inputs, tmp_path):  # noqa: F811
    src, batch, remote, _, tickets = inputs
    sheet, out, empty = tmp_path / "sheet", tmp_path / "out", tmp_path / "silent"
    empty.mkdir()
    pairs.prepare(batch, sheet, source=src, reconciled={"targeted": remote, "silent": empty})
    rows = load(sheet / "private.json")["runs"]
    marks = load(sheet / "grades.json")
    for name, ticket in tickets.items():
        row = rows[ticket]
        if row["original"] is None or name == "FL04-r1":
            continue
        marks["grades"][row["original"]] = name in ("FL01-r2", "FL02-r1")
        if row["arms"]["baseline"]["state"] == "changed":
            marks["grades"][row["arms"]["baseline"]["code"]] = name != "FL01-r2"
    summary = pairs.score(sheet, save(tmp_path / "marks.json", marks), out)
    detail = load(out / "distinct.json")
    assert detail["report_check"] == "verified" and detail["batch"] == marks["batch"]
    assert detail["runs"] == 7 and len(detail["comparisons"]) == 3
    assert summary["arms"]["baseline"]["paired"] == 4
    changed = detail["changed"]
    for name, expected in (("baseline", (4, 3, 2, 1, 1)), ("targeted", (2, 1, 1, 0, 1))):
        counts = changed[name]
        assert counts["changed"] == counts["runs"] and not counts["unchanged"]
        keys = ("runs", "paired", "fixed", "regressed", "unjudged")
        assert tuple(counts[k] for k in keys) == expected
    assert changed["silent"]["runs"] == 0
    comparison = _comparison(detail, "baseline", "targeted")
    assert comparison["same_original"] == 1
    assert comparison["same_revision"] == 2
    assert comparison["unavailable"] == 3
    assert comparison["different"] == comparison["left_changed"] == _subset(
        1, _bins(both=1), passed=_bins(right=1)
    )
    assert comparison["both_changed"] == comparison["right_changed"] == _subset()
    assert _comparison(detail, "baseline", "silent")["unavailable"] == 7
    assert _comparison(detail, "targeted", "silent")["unavailable"] == 7
    for token in ("FL01", "private-prompt", *tickets.values(), *marks["grades"]):
        assert token not in json.dumps(detail)


def test_two_distinct_edits_require_the_original_mark_as_well_as_both_revisions(tmp_path):
    src, batch, sheet, out = (tmp_path / folder for folder in ("src", "batch", "sheet", "out"))
    src.mkdir()
    # On the final run only the wording is eligible. All runs compare within their own ticket.
    outcomes = [
        (False, False, True),
        (True, False, None),
        (False, None, False),
        (None, True, False),
        (True, False, True),
    ]
    names = {}
    for index, outcome in enumerate(outcomes):
        raw = _case(index % 2 == 0)
        if index == len(outcomes) - 1:
            report = json.loads(raw["result"])
            report["root_causes"].reverse()
            _answer(raw, report)
        name = f"FL{index // 3 + 1:02d}-r{index % 3 + 1}.json"
        names[name] = outcome
        save(src / name, raw)
    review.prepare(src, batch)
    pairs.prepare(batch, sheet, source=src, wording=True, scope_trial=True)
    marks = load(sheet / "grades.json")
    for row in load(sheet / "private.json")["runs"].values():
        codes = [row["original"], *(row["arms"][arm]["code"] for arm in ("wording", "scope_trial"))]
        for code, value in zip(codes, names[row["source"]], strict=True):
            marks["grades"][code] = value
    pairs.score(sheet, save(tmp_path / "marks.json", marks), out)
    detail = load(out / "distinct.json")
    pair = _comparison(detail, "wording", "scope_trial")
    assert pair["different"] == _subset(
        5, _bins(both=2, left=1, right=1, neither=1), passed=_bins(right=1), failed=_bins(right=1)
    )
    assert pair["both_changed"] == _subset(
        4, _bins(both=1, left=1, right=1, neither=1), failed=_bins(right=1)
    )
    assert pair["left_changed"] == _subset(1, _bins(both=1), passed=_bins(right=1))
    assert pair["right_changed"] == _subset()
    baseline = _comparison(detail, "baseline", "scope_trial")
    assert baseline["same_original"] == 1
    assert baseline["right_changed"] == baseline["different"] == _subset(
        4, _bins(both=2, left=1, neither=1), failed=_bins(right=1, neither=1)
    )
    assert detail["changed"]["baseline"]["runs"] == 0
    assert detail["changed"]["scope_trial"]["unjudged"] == 2


def test_no_grades_needs_only_the_bound_sheet_mapping_and_cannot_imply_recovery(tmp_path):
    src, batch, _ = prepare_one(tmp_path, _case(True))
    sheet, out = tmp_path / "sheet", tmp_path / "out"
    pairs.prepare(batch, sheet, source=src, scope_trial=True)
    (sheet / "reports.json").unlink()
    pairs.score(sheet, sheet / "grades.json", out)
    detail = load(out / "distinct.json")
    assert detail["report_check"] == "no_grades"
    counts = detail["changed"]["scope_trial"]
    assert counts["unjudged"] == counts["runs"] == 1
    assert counts["fixed"] == counts["regressed"] == counts["paired"] == 0
    pair = _comparison(detail, "baseline", "scope_trial")
    assert pair["right_changed"] == pair["different"] == _subset(1, _bins(neither=1))


@pytest.mark.parametrize("graded", [False, True])
def test_source_free_sheet_does_not_claim_text_differences(inputs, tmp_path, graded):  # noqa: F811
    _, batch, remote, *_ = inputs
    sheet, out = tmp_path / "sheet", tmp_path / "out"
    pairs.prepare(batch, sheet, reconciled={"targeted": remote})
    marks = load(sheet / "grades.json")
    if graded:
        marks["grades"] = dict.fromkeys(marks["grades"], True)
    pairs.score(sheet, save(tmp_path / "marks.json", marks), out)
    assert (out / "matched.json").is_file()
    assert not (out / "distinct.json").exists()


@pytest.mark.parametrize("reference", ["详见根因（二）。", "详见根因: 2。", "详见次要原因。"])
def test_scope_keeps_original_when_explanation_still_references_secondary(tmp_path, reference):
    raw = _case(True)
    report = json.loads(raw["result"])
    report["explanation"] = reference
    _answer(raw, report)
    assert claim_focus.project(raw)["state"] == "separated"
    src, batch, spec = prepare_one(tmp_path, raw)
    sheet = tmp_path / "sheet"
    pairs.prepare(batch, sheet, source=src, scope_trial=True)
    row = load(sheet / "private.json")["runs"][spec.parent.name]
    arm = row["arms"]["scope_trial"]
    assert arm["state"] == "unchanged" and arm["code"] == row["original"]
    answers = load(sheet / "reports.json")["answers"]
    assert len(answers) == 1 and answers[row["original"]]["report"] == report
