"""Exercise batch-to-pilot policy dispatch with synthetic replies and a temporary journal."""

import json
import subprocess

import pytest
import test_coach_experiment_cli as v1
from test_cart_experiment_cli import _read
from test_coach_experiment import COUNT, KEY, MODE, _empty_kind
from test_coach_experiment_v2 import V2, tagged_v2
from test_coach_pilot_v2 import FLAG, INNER, OTHERS
from test_coach_pilot_v2 import _child as _pilot_input
from test_query_arguments_history import _history

from scripts import holmes_batch as batch
from scripts import holmes_pilot as pilot
from triage import coach_feedback

stub_pilot, experiment, trial = v1.stub_pilot, v1.experiment, v1.trial


@pytest.fixture(autouse=True)
def _isolate(trial, tmp_path, monkeypatch):
    assert batch.REPO == pilot.REPO == tmp_path and trial.out.is_relative_to(tmp_path)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("unexpected subprocess"))

    def ask(command, env, path):
        trial.asks.append(command)
        # The first investigation has two repairable requests in one turn. The next
        # has a real tool reply, but insufficient evidence to offer any correction.
        raw = tagged_v2(["table", "jq"]) if INNER in command and len(trial.asks) == 1 else _empty_kind()
        raw["messages"][1]["content"] = command[command.index("ask") + 1]
        return _pilot_input(raw)

    monkeypatch.setattr(pilot.holmes_io, "run_cli", ask)


@pytest.mark.parametrize("options", [[], ["--prompt", "v4", "--log-window-ms"]])
def test_explicit_v2_counts_verified_hints_including_zero_and_preserves_prompt(trial, options):
    assert trial.invoke(FLAG, *options, "--repeats", "2") == 0
    assert len(trial.pilots) == len(trial.asks) == 2
    for command, ask in zip(trial.pilots, trial.asks, strict=True):
        assert command.count(FLAG) == 1 and v1.FLAG not in command
        assert ask.count(INNER) == 1 and v1.INNER not in ask
        assert ("--with-window-ms" in ask) == ("--log-window-ms" in options)
        assert ask[ask.index("ask") + 1] == trial.original
    plan = _read(trial.out / ".batch/plan.json")["plan"]
    assert plan[KEY] == V2 == coach_feedback.ARGUMENT_MODE and COUNT not in plan
    rows = [json.loads(line) for line in (trial.out / "runs.jsonl").read_text(encoding="utf8").splitlines()]
    assert [(row["tool_calls"], row[COUNT]) for row in rows] == [(2, 2), (1, 0)]
    for row in rows:
        answer = _read(batch.REPO / row["answer_file"])
        assert row[KEY] == answer[KEY] == V2 and type(row[COUNT]) is int and COUNT not in answer
        assert row["prompt_version"] == answer["prompt_version"] == "v4"
        assert answer["prompt"] == trial.original and not row.get("error")
    summary = (trial.out / "summary.md").read_text(encoding="utf8")
    assert V2 in summary and MODE not in summary and coach_feedback.KEY not in summary
    assert "1 recorded at least one verified hint" in summary and "2 hints overall" in summary


@pytest.mark.parametrize("other", [v1.FLAG, *OTHERS, "--accept-legacy"])
def test_cannot_combine_feedback_adapters_or_adopt_legacy(trial, other):
    with pytest.raises(SystemExit) as exc:
        trial.invoke(other, FLAG)
    assert exc.value.code == 2 and not trial.out.exists() and not trial.pilots and not trial.lifecycle


def test_abbreviation_does_not_opt_in_to_v2(trial):
    with pytest.raises(SystemExit) as exc:
        trial.invoke("--coach-feedback-v")
    assert exc.value.code == 2 and not trial.out.exists() and not trial.pilots


@pytest.mark.parametrize(
    "patch,prompt",
    [
        ({"app": "other"}, "v4"),
        ({"bank": 3}, "v4"),
        ({"pool": "test"}, "auto"),
        ({"pool": "val"}, "v4"),
        ({"split": "holdout"}, "v4"),
        ({}, "v3"),
    ],
)
def test_reject_entire_batch_before_starting_even_the_eligible_member(trial, patch, prompt):
    trial.scenarios.append({**trial.scenarios[0], "id": "S02", **patch})
    with pytest.raises(SystemExit, match=FLAG):
        trial.invoke(FLAG, "--scenarios", "S01,S02", "--prompt", prompt, "--finalize")
    assert not trial.out.exists() and not trial.lifecycle and not trial.asks and not trial.pilots


@pytest.mark.parametrize(
    "value,flag,mode",
    [(True, v1.FLAG, MODE), (MODE, v1.FLAG, MODE), (V2, FLAG, V2), (False, None, None), (None, None, None)],
)
def test_run_one_preserves_legacy_bool_and_explicit_modes(trial, tmp_path, value, flag, mode):
    answer = tmp_path / "answer.json"
    row = batch.run_one("S01", answer, 5, [], coach_feedback=value)
    assert not row.get("error")
    (command,) = trial.pilots
    assert [arg for arg in command if arg in (v1.FLAG, FLAG)] == ([flag] if flag else [])
    saved = _read(answer)
    if mode is None:
        assert KEY not in row and KEY not in saved and COUNT not in row
    else:
        assert row[KEY] == saved[KEY] == mode
        assert row[COUNT] == (2 if mode == V2 else 0)


@pytest.mark.parametrize("value", [0, 1, "", "tool-errors-v3", "true", [], {}])
def test_run_one_rejects_invalid_selectors_before_dispatch(trial, tmp_path, value):
    with pytest.raises(ValueError):
        batch.run_one("S01", tmp_path / "answer.json", 5, [], coach_feedback=value)
    assert not trial.pilots and not trial.lifecycle


@pytest.mark.parametrize("damage", ["lost_hint", "v1_mode", "missing_mode", "reported_count"])
def test_recheck_receipt_before_grading_without_losing_usage(trial, monkeypatch, damage):
    raw = tagged_v2(["table", "jq"])
    if damage == "lost_hint":
        raw["messages"][3] = _history(["table", "jq"])["messages"][3]
    elif damage == "v1_mode":
        raw[KEY] = MODE
    elif damage == "missing_mode":
        del raw[KEY]
    else:
        raw[COUNT] = 2
    v1._child(trial, monkeypatch, raw)
    assert trial.invoke(FLAG, "--repeats", "2") == 1
    row = _read(trial.out / "runs.jsonl")
    expected = "invalid_coach_feedback" if damage == "lost_hint" else "unexpected_coach_feedback_mode"
    assert row["error"] == expected and row[KEY] == V2 and row["grade"] is None and COUNT not in row
    assert row["total_tokens"] == raw["total_tokens"] and len(trial.pilots) == 1
    assert not (trial.out / "S01-r1.json").exists()


@pytest.mark.parametrize("flag", [v1.FLAG, FLAG])
def test_untagged_query_is_zero_exposure_for_v1_but_a_paid_failure_for_v2(trial, monkeypatch, flag):
    raw = _pilot_input(_history(["jq"]))
    raw["messages"][1]["content"] = trial.original
    tokens = raw["total_tokens"]
    monkeypatch.setattr(pilot.holmes_io, "run_cli", lambda *args: raw)
    status = trial.invoke(flag)
    row = _read(trial.out / "runs.jsonl")
    saved = _read(batch.REPO / row["answer_file"])
    summary = (trial.out / "summary.md").read_text(encoding="utf8")
    assert saved["total_tokens"] == row["total_tokens"] == tokens and trial.lifecycle[-1] == "reset"
    if flag == v1.FLAG:
        assert status == 0 and saved[KEY] == row[KEY] == MODE and row[COUNT] == 0
        assert MODE in summary and V2 not in summary and "0 hints overall" in summary
    else:
        assert status == 1 and saved[KEY] == row[KEY] == V2 and saved["error"] == "invalid_coach_feedback"
        assert row["error"] == "pilot_exit" and row["usage_incomplete"] and row["grade"] is None
        assert COUNT not in row and COUNT not in saved and "hints overall" not in summary
        assert f"| Failed | 1 | {tokens} |" in summary and not (trial.out / "S01-r1.json").exists()
