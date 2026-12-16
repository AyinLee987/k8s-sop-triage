"""In-memory synthetic keyword flags and blind verdicts with distinct token weights."""

import json
from copy import deepcopy

import pytest

from scripts import keyword_screen_audit as audit


@pytest.fixture
def cohort():
    rows, tokens, labels = {}, {}, {}
    cases = [
        (True, True, True, True, 1),
        (False, True, True, True, 2),
        (True, False, True, False, 4),
        (False, False, False, True, 8),
        (True, False, False, False, 16),
        (False, False, False, False, 0),
    ]
    for i, (passed, auto, cause, evidence, usage) in enumerate(cases):
        sid = "PrivateOne" if i < 3 else "PrivateTwo"
        repeat = i % 3 + 1
        code = sid + "-" + "CAB"[repeat - 1]
        labels[f"{sid}-r{repeat}.json"] = {"passed": passed}
        rows[code] = {
            "scenario": sid,
            "repeat": repeat,
            "frame": "prod",
            "metrics": False,
            "prompt_version": "v4",
            "noise": [],
            "grade": {
                "auto_correct": auto,
                "cause_hits": ["PrivateCause", "PrivateCause2"] if cause else [],
                "evidence_hits": ["PrivateEvidence"] if evidence else [],
                "root_causes": [{"ok": True, "object": "PrivateObject"}],
            },
        }
        tokens[code] = usage
    return audit.compare_grades.CheckedBatch(None, rows, tokens, None), labels


def test_all_three_tables_use_the_final_verdict_and_the_primary_lists_only(cohort):
    batch, labels = cohort
    before = deepcopy(cohort)
    report = audit.summarize(batch, labels)
    assert cohort == before
    assert "Private" not in json.dumps(report)
    assert (report["questions"], report["runs"], report["passes"], report["total_tokens"]) == (2, 6, 3, 31)
    for field, expected in {
        "auto_correct": [(1, 1), (1, 2), (2, 20), (2, 8)],
        "cause_hits": [(2, 5), (1, 2), (1, 16), (2, 8)],
        "evidence_hits": [(1, 1), (2, 10), (2, 20), (1, 0)],
    }.items():
        cells = [report[field][flag][label] for flag in ("positive", "negative") for label in ("pass", "fail")]
        assert cells == [{"count": n, "total_tokens": t} for n, t in expected]
    assert report == audit.summarize(batch._replace(rows=dict(reversed(batch.rows.items()))), labels)


@pytest.mark.parametrize("field", ["auto_correct", "cause_hits", "evidence_hits"])
@pytest.mark.parametrize("value", [None, 0, 1, "PrivateValue", {}, [None], [" "], [1]])
def test_wrong_types_are_never_treated_as_missing_hits(cohort, field, value):
    batch, labels = cohort
    batch.rows["PrivateOne-C"]["grade"][field] = value
    with pytest.raises(ValueError):
        audit.summarize(batch, labels)


@pytest.mark.parametrize("field", ["auto_correct", "cause_hits", "evidence_hits"])
def test_incomplete_legacy_grade_is_rejected(cohort, field):
    batch, labels = cohort
    del batch.rows["PrivateOne-C"]["grade"][field]
    with pytest.raises(ValueError):
        audit.summarize(batch, labels)


@pytest.mark.parametrize(
    "change",
    [
        {"scenario": "PrivateOther"},
        {"repeat": 2},
        {"repeat": True},
        {"repeat": 4},
        {"frame": "none"},
        {"metrics": True},
        {"metrics": 0},
        {"prompt_version": "v3"},
        {"noise": ["PrivateNoise"]},
        {"grade": None},
    ],
)
def test_partial_duplicate_or_unrelated_investigations_are_refused(cohort, change):
    batch, labels = cohort
    batch.rows["PrivateOne-C"].update(change)
    with pytest.raises(ValueError):
        audit.summarize(batch, labels)


@pytest.mark.parametrize("status", [None, False, "matched", "unavailable"])
def test_new_keyword_rules_cannot_enter_the_historical_audit(cohort, status):
    batch, labels = cohort
    batch.rows["PrivateOne-C"]["grade"]["keyword_status"] = status
    with pytest.raises(ValueError):
        audit.summarize(batch, labels)


@pytest.mark.parametrize("value", [None, False, -1, 2**63, "0", 0.5])
def test_unknown_or_invalid_costs_cannot_be_assigned_zero_tokens(cohort, value):
    batch, labels = cohort
    batch.tokens["PrivateOne-C"] = value
    with pytest.raises(ValueError):
        audit.summarize(batch, labels)


def test_verdict_must_be_boolean_and_join_must_be_complete(cohort):
    batch, labels = cohort
    with pytest.raises(ValueError):
        audit.summarize(batch, labels | {"PrivateOne-r2.json": {"passed": 1}})
    with pytest.raises(ValueError):
        audit.summarize(batch, labels | {"PrivateOne-r4.json": {"passed": True}})
    del batch.tokens["PrivateOne-A"]
    with pytest.raises(ValueError):
        audit.summarize(batch, labels)


def test_cli_uses_only_checked_inputs_and_never_emits_identifiers(monkeypatch, cohort, capsys):
    batch, labels = cohort
    key = {code: {} for code in batch.rows}
    grades = {code: {"run": code} for code in key}

    def load(path):
        assert path == audit.review_audit.GRADES / "grades_final.json"
        return grades, key

    def match(rows, mapping):
        assert rows == list(grades.values()) and mapping is key
        return labels

    def checked(mapping):
        assert mapping is key
        return {"PrivateBatch": batch}

    monkeypatch.setattr(audit.compare_grades, "load", load)
    monkeypatch.setattr(audit.review_audit, "match", match)
    monkeypatch.setattr(audit.compare_grades, "checked_batches", checked)
    audit.main([])
    result = capsys.readouterr()
    assert not result.err and "Private" not in result.out
    assert json.loads(result.out) == audit.summarize(batch, labels)
    batch.tokens["PrivateOne-C"] = None
    with pytest.raises(SystemExit):
        audit.main([])
    result = capsys.readouterr()
    assert not result.out and "Private" not in result.err
