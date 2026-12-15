"""Precommitted readers are evaluated as submitted. This suite never loads archived records."""

import json
import sys
from copy import deepcopy
from hashlib import sha256

import pytest

from experiments.log_sample import route_trial as trial


def example():
    panels, answers = {}, {}
    for index, arm in enumerate(trial.ARMS):
        ident = f"opaque{index}"
        expected = [None, "N", None, 1, "U", None, 0] if index == 0 else [5, "N", 3, 1, "Y", 0, 2]
        row = {
            "id": ident,
            "profile": "synthetic",
            "arm": arm,
            "side": 0,
            "arrival": 2,
            "tokens": (0, 200, 24)[index],
            "text": f"unseen-{arm}",
            "expected": expected,
        }
        panels[ident] = [row]
        answers[ident] = [[ident, *expected]]
    return panels, {"commitment": trial.seal(panels), "responses": answers}


def test_appropriate_abstentions_are_correct_but_do_not_count_as_resolved():
    panels, saved = example()
    snapshot = deepcopy(saved)
    result = trial.evaluate(panels, saved)
    assert saved == snapshot
    assert result["summary"]["summary"]["verdicts_correct"] == 2
    assert result["summary"]["summary"]["decidable_correct"] == 1
    assert result["summary"]["summary"]["correct_unknown"] == 1
    assert result["summary"]["summary"]["exact_count_correct"] == 0
    assert result["summary"]["one_count"]["earliest_correct"] == 2
    assert result["summary"]["one_count"]["later_correct"] == 1
    assert result["paired"]["both_enriched_correct"] == 1
    assert result["paired"]["routes_gained_verdict"] == result["paired"]["one_count_gained_exact"] == 1
    for rows in panels.values():
        rows[0]["tokens"] = None
    assert trial.evaluate(panels, saved)["additional_reference_tokens"] is None


def test_errors_are_measured_not_discarded():
    panels, saved = example()
    answers = saved["responses"]
    answers["opaque0"][0][1:] = [5, "Y", 0, 1, "Y", 0, 1]
    answers["opaque2"][0][1:] = [5, "U", 3, 0, "Y", 1, 1]
    result = trial.evaluate(panels, saved)
    assert result["summary"]["summary"]["unsupported_certainty"] == 1
    assert result["summary"]["summary"]["wrong_count"] == 1
    assert result["summary"]["summary"]["reversed"] == 1
    assert result["summary"]["one_count"]["missed_decision"] == 1
    assert result["summary"]["one_count"]["later_correct"] == 0
    assert result["summary"]["one_count"]["earliest_correct"] == 0
    assert result["summary"]["one_count"]["counterexamples_correct"] == 1
    assert result["paired"]["only_full_correct"] == 1
    assert result["paired"]["one_count_lost_verdict"] == 0


@pytest.mark.parametrize(
    "index,value", [(0, "another"), (1, True), (2, "?"), (3, -1), (4, False), (5, 1), (6, 1.5), (7, 3)]
)
def test_malformed_answers_are_not_silently_scored(index, value):
    panels, saved = example()
    saved["responses"]["opaque1"][0][index] = value
    with pytest.raises(ValueError):
        trial.evaluate(panels, saved)


@pytest.mark.parametrize(
    "edit", ["panel", "repeat", "stale", "text", "answers", "missing_condition", "side", "arrival"]
)
def test_no_partial_comparisons_or_answer_key_changes(edit):
    panels, saved = example()
    if edit == "panel":
        saved["responses"].pop("opaque0")
    elif edit == "repeat":
        saved["responses"]["opaque1"] *= 2
    elif edit == "stale":
        saved["commitment"] = "0" * 64
    elif edit == "text":
        panels["opaque0"][0]["text"] = "modified"
    elif edit == "answers":
        panels["opaque0"][0]["expected"][0] = 9
    elif edit == "missing_condition":
        panels.pop("opaque0")
        saved["responses"].pop("opaque0")
        saved["commitment"] = trial.seal(panels)
    else:
        panels["opaque1"][0][edit] = 3
    with pytest.raises(ValueError):
        trial.evaluate(panels, saved)


def test_cli_preserves_the_first_file_and_rejects_mismatches_before_writing(tmp_path, monkeypatch):
    panels, saved = example()
    fixture = tmp_path / "answers.json"
    monkeypatch.setattr(trial, "FIXTURE", fixture)
    monkeypatch.setattr(trial, "panels", lambda counter=None: panels)
    out = tmp_path / "result.json"
    monkeypatch.setattr(sys, "argv", ["trial", "--out", str(out)])
    fixture.write_text(json.dumps(saved) + "[]", encoding="utf8")
    with pytest.raises(ValueError):
        trial.main()
    assert not out.exists()
    fixture.write_text(json.dumps(saved), encoding="utf8")
    trial.main()
    original = out.read_bytes()
    assert json.loads(original) == trial.evaluate(panels, saved)
    with pytest.raises(SystemExit):
        trial.main()
    assert out.read_bytes() == original


def test_committed_reader_responses_have_not_changed():
    answers = json.loads(trial.FIXTURE.read_bytes())
    assert answers["commitment"] == "42ff23240d6877f7218808640c0295d6d5a8ce86f622bb2afd80948ebb264c24"
    assert len(answers["responses"]) == 9
    canonical = json.dumps(answers["responses"], sort_keys=True, separators=(",", ":"))
    assert (
        sha256(canonical.encode()).hexdigest()
        == "286fc050ed8bd97daa9092c0375375232672ccad680cb10bf5feb02f0837dfaa"
    )
