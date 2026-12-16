"""Bind independent grades to exactly the synthetic reports displayed on their blind sheet."""

import pytest
from test_review_tool_localization import _batch, _labels
from test_review_wording import _mixed
from test_tool_localization_query import _raw, _table
from test_trajectory_draft import load, prepare_one, save

from scripts import review_pairs as pairs
from triage.reviewer import digest

_PRIVATE = "private-replacement-text"


def _sheet(root, *, evidence=True, wording=True):
    src, batch, spec = prepare_one(root, _mixed())
    sheet = root / "blind"
    pairs.prepare(batch, sheet, source=src, tool_evidence=evidence, wording=wording)
    return sheet, spec.parent.name


def _reject(sheet, grades, capsys):
    out = sheet.parent / "invalid"
    with pytest.raises(SystemExit) as exc:
        pairs.main(["score", str(sheet), "--grades", str(grades), "--out", str(out)])
    assert exc.value.code == 2 and not out.exists()
    captured = capsys.readouterr()
    assert not captured.out and _PRIVATE not in captured.err and str(sheet) not in captured.err


@pytest.mark.parametrize("evidence", [False, True])
@pytest.mark.parametrize("wording", [False, True])
def test_answers_digest_binds_every_displayed_view_but_ignores_mapping_order(tmp_path, evidence, wording):
    sheet, ticket = _sheet(tmp_path, evidence=evidence, wording=wording)
    key, reports, grades = [load(sheet / name) for name in ("private.json", "reports.json", "grades.json")]
    answers = reports["answers"]
    assert key["answers_digest"] == digest(answers)
    assert reports["batch"] == grades["batch"] == digest(key)
    assert len(answers) == (3 if wording else 2)
    assert set(answers) == set(grades["grades"])
    for item in answers.values():
        item["report"] = dict(reversed(item["report"].items()))
    reports["answers"] = dict(reversed(answers.items()))
    save(sheet / "reports.json", dict(reversed(reports.items())))
    row = key["runs"][ticket]
    grades["grades"][row["original"]] = False
    grades["grades"][row["arms"]["baseline"]["code"]] = True
    out = tmp_path / "scored"
    result = pairs.score(sheet, save(tmp_path / "marks.json", grades), out)
    assert result["report_check"] == load(out / "summary.json")["report_check"] == "verified"
    assert result["arms"]["baseline"]["fixed"] == 1


@pytest.mark.parametrize(
    "damage",
    [
        "missing",
        "stale",
        "extra_top",
        "missing_answers",
        "extra_id",
        "lost_id",
        "renamed_id",
        "swapped",
        "wrong_question",
        "lost_question",
        "extra_field",
        "original",
        "ungraded_wording",
        "reordered_claims",
    ],
)
def test_a_single_false_grade_requires_the_entire_original_sheet(tmp_path, capsys, damage):
    sheet, ticket = _sheet(tmp_path)
    path = sheet / "reports.json"
    row = load(sheet / "private.json")["runs"][ticket]
    first, second = row["original"], row["arms"]["wording"]["code"]
    reports = load(path)
    answers = reports["answers"]
    # A pristine copy beside the supplied marks must not replace the actual blind sheet.
    save(tmp_path / "reports.json", reports)
    marks = {"batch": reports["batch"], "grades": {first: False}}
    grades = save(tmp_path / "marks.json", marks)
    if damage == "missing":
        path.unlink()
    elif damage == "stale":
        reports["batch"] = "f" * 64
    elif damage == "extra_top":
        reports["grade"] = _PRIVATE
    elif damage == "missing_answers":
        del reports["answers"]
    elif damage == "extra_id":
        answers["f" * 32] = answers[second]
    elif damage == "lost_id":
        del answers[second]
    elif damage == "renamed_id":
        answers["e" * 32] = answers.pop(second)
    elif damage == "swapped":
        answers[first], answers[second] = answers[second], answers[first]
    elif damage == "wrong_question":
        answers[second]["question"] = "f" * 32
    elif damage == "lost_question":
        del answers[first]["question"]
    elif damage == "extra_field":
        answers[second]["report"]["private"] = _PRIVATE
    elif damage == "original":
        answers[first]["report"]["root_causes"][1]["cause"] = _PRIVATE
    elif damage == "ungraded_wording":
        answers[second]["report"]["root_causes"][3]["explains"] = _PRIVATE
    else:
        answers[first]["report"]["root_causes"].reverse()
    if damage != "missing":
        save(path, reports)
    _reject(sheet, grades, capsys)


@pytest.mark.parametrize("value", [None, "", "0" * 64])
def test_invalid_present_binding_cannot_fall_back_to_legacy_scoring(tmp_path, capsys, value):
    sheet, ticket = _sheet(tmp_path, evidence=False, wording=False)
    key = load(sheet / "private.json")
    key["answers_digest"] = value
    save(sheet / "private.json", key)
    path = sheet / "reports.json"
    save(path, {**load(path), "batch": digest(key)})
    marks = {"batch": digest(key), "grades": {key["runs"][ticket]["original"]: True}}
    _reject(sheet, save(tmp_path / "marks.json", marks), capsys)


@pytest.mark.parametrize("evidence", [False, True])
@pytest.mark.parametrize("absent", [False, True])
def test_first_error_labels_need_no_report_when_all_grades_are_blank(tmp_path, evidence, absent):
    src, batch, ticket = _batch(tmp_path, _raw([_table()]))
    sheet, out = tmp_path / "blind", tmp_path / "results"
    pairs.prepare(batch, sheet, source=src, tool_evidence=evidence)
    path = sheet / "reports.json"
    if absent:
        path.unlink()
    else:
        path.write_text("deliberately invalid JSON", encoding="utf8")
    label = {"kind": "tool", "turns": [1, 1]}
    if evidence:
        label["calls"] = [1]
    result = pairs.score(sheet, sheet / "grades.json", out, first_errors=_labels(sheet, ticket, label))
    assert result["report_check"] == load(out / "summary.json")["report_check"] == "no_grades"
    assert load(out / "localization.json")["runs"][ticket]["label"] == label
    if evidence:
        assert load(out / "tool-localization.json")["runs"][ticket]["call_exact"] is True


@pytest.mark.parametrize("mode", ["source_free", "legacy_v1", "legacy_v2"])
def test_grades_remain_usable_but_explicitly_unbound_on_old_or_source_free_sheets(tmp_path, mode):
    src, batch, spec = prepare_one(tmp_path, _mixed())
    sheet, out = tmp_path / "blind", tmp_path / "scored"
    pairs.prepare(
        batch, sheet, source=None if mode == "source_free" else src, tool_evidence=mode == "legacy_v2"
    )
    key = load(sheet / "private.json")
    if mode != "source_free":
        del key["answers_digest"]
        save(sheet / "private.json", key)
        (sheet / "reports.json").unlink()
    assert "answers_digest" not in key and not (sheet / "reports.json").exists()
    row = key["runs"][spec.parent.name]
    marks = {"batch": digest(key), "grades": {row["original"]: False, row["arms"]["baseline"]["code"]: True}}
    result = pairs.score(sheet, save(tmp_path / "marks.json", marks), out)
    assert result["report_check"] == load(out / "summary.json")["report_check"] == "unbound"
    assert result["arms"]["baseline"]["fixed"] == 1
