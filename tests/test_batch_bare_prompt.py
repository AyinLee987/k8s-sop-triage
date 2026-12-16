"""Bare-prompt batches must not inherit the old production preface on resume or in grading."""

import json
from hashlib import sha256

import pytest
import test_log_assertion_cli as stubs

from triage import feedback_pair_inputs, grading_feedback, prompt_frame
from triage.batch_journal import Journal
from triage.grading import digest

stub_pilot, experiment, trial = stubs.stub_pilot, stubs.experiment, stubs.trial
FLAGS = ("--frame", "none")


def pending(trial, monkeypatch, damage):
    original = Journal.stage

    def crash(*args, **kwargs):
        original(*args, **kwargs)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(Journal, "stage", crash)
        with pytest.raises(KeyboardInterrupt):
            trial.invoke(*FLAGS, "--max-starts", "1")
    folder = trial.out / ".batch"
    manifest = folder / "plan.json"
    config = json.loads(manifest.read_bytes())
    ready = folder / "ready-1.json"
    packet = json.loads(ready.read_bytes())
    row = packet["row"]
    attempt = folder / "attempts" / row["dispatch"] / "S01-r1.json"
    raw = json.loads(attempt.read_bytes())
    if damage in ("legacy", "plan"):
        config["plan"].pop(prompt_frame.PLAN)
        manifest.write_text(json.dumps(config), encoding="utf8")
    if damage in ("legacy", "row"):
        row.pop(prompt_frame.RECEIPT)
    if damage in ("legacy", "raw"):
        raw.pop(prompt_frame.RECEIPT)
    if damage in ("legacy", "preface"):
        raw["prompt"] = trial.original
    attempt.write_bytes(json.dumps(raw).encode())
    row["answer_sha256"] = packet["sha256"] = sha256(attempt.read_bytes()).hexdigest()
    packet["row_sha256"] = digest(row)
    ready.write_text(json.dumps(packet), encoding="utf8")
    return ready, manifest, row, raw


@pytest.mark.parametrize("more", [True, False])
def test_old_pending_is_preserved_but_never_extended(trial, monkeypatch, more):
    ready, manifest, row, raw = pending(trial, monkeypatch, "legacy")
    before = manifest.read_bytes()
    if more:
        with pytest.raises(SystemExit, match="historical frame=none"):
            trial.invoke(*FLAGS, "--max-starts", "8", "--repeats", "2")
    else:
        assert trial.invoke(*FLAGS) == trial.invoke(*FLAGS) == 0
    assert manifest.read_bytes() == before
    assert len(trial.asks) == 1 and not ready.exists()
    assert json.loads((trial.out / "runs.jsonl").read_bytes()) == row
    assert json.loads((trial.out / "S01-r1.json").read_bytes()) == raw
    assert "bare-prompt control" in (trial.out / "summary.md").read_text(encoding="utf8")
    config = json.loads(before)
    grading_feedback.check_plan(config["plan"], [row], True)
    grading_feedback.check_answer(raw, row, trial.scenarios[0])
    with pytest.raises(ValueError, match="historical frame=none"):
        feedback_pair_inputs._settings(config)


@pytest.mark.parametrize("damage", ["row", "raw", "preface", "plan"])
def test_pending_disagreement_blocks_budget_publication_and_grading(trial, monkeypatch, damage):
    ready, manifest, row, raw = pending(trial, monkeypatch, damage)
    before = manifest.read_bytes(), ready.read_bytes()
    with pytest.raises(SystemExit, match="bare prompt"):
        trial.invoke(*FLAGS, "--max-starts", "9", "--repeats", "2")
    assert before == (manifest.read_bytes(), ready.read_bytes())
    assert len(trial.asks) == 1 and not (trial.out / "S01-r1.json").exists()
    with pytest.raises(ValueError, match="bare prompt"):
        grading_feedback.check_plan(json.loads(before[0])["plan"], [row], True)
        grading_feedback.check_answer(raw, row, trial.scenarios[0])


def test_new_bare_plan_qualifies_for_pairing_only_with_all_receipts(trial, monkeypatch):
    _, manifest, row, raw = pending(trial, monkeypatch, "valid")
    assert trial.invoke(*FLAGS) == 0
    assert len(trial.asks) == 1
    config = json.loads(manifest.read_bytes())
    plan = config["plan"]
    grading_feedback.check_plan(plan, [row], True)
    grading_feedback.check_answer(raw, row, trial.scenarios[0])
    feedback_pair_inputs._settings(config)
    for bad in (None, {}, {"S01": "v3"}, {"S01": "v4", "S02": "v4"}):
        plan[prompt_frame.PLAN] = bad
        with pytest.raises(ValueError, match="bare prompt"):
            grading_feedback.check_plan(plan, [row], True)
        with pytest.raises(ValueError, match="verified bare"):
            feedback_pair_inputs._settings(config)
