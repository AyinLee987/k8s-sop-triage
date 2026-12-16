"""Run the pilot and batch parsers against synthetic V4 answers and a temporary journal."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
import test_log_assertion_cli as learning
from test_cart_experiment_cli import _read, _write
from test_coach_experiment import tagged

from scripts import holmes_batch as batch
from scripts import holmes_pilot as pilot
from triage import coach_experiment, coach_feedback, log_feedback

stub_pilot, experiment, trial = learning.stub_pilot, learning.experiment, learning.trial
FLAG, INNER = "--coach-feedback", "--with-coach-feedback"
MODE, COUNT, VERSION = "coach_feedback_mode", "coach_hint_count", "tool-errors-v1"
OTHERS = ("log", "endpoint", "cart")


@pytest.fixture(autouse=True)
def _isolate(trial, tmp_path, monkeypatch):
    # The learning fixture already replaces environment, scenarios, lifecycle, observations,
    # grading, package preflight and subprocess.run. Do not permit any real child process.
    assert batch.REPO == pilot.REPO == tmp_path and trial.out.is_relative_to(tmp_path)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("unexpected subprocess"))
    ordinary = pilot.holmes_io.run_cli

    def ask(command, env, path):
        if INNER not in command:
            return ordinary(command, env, path)
        trial.asks.append(command)
        prompt = command[command.index("ask") + 1]
        if len(trial.asks) == 1:
            raw = tagged()
            del raw[MODE], raw["prompt_version"]
            raw["messages"][1]["content"] = prompt
            return raw
        return {
            "result": "synthetic",
            "total_tokens": 17,
            "num_llm_calls": 1,
            "messages": [{"role": "user", "content": prompt}, {"role": "assistant", "content": "synthetic"}],
            "tool_calls": [],
        }

    monkeypatch.setattr(pilot.holmes_io, "run_cli", ask)


def _child(trial, monkeypatch, raw):
    """Bypass the pilot to simulate a damaged receipt arriving at the batch boundary."""

    def child(command, **kwargs):
        trial.pilots.append(command)
        _write(Path(command[command.index("--out") + 1]), raw)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", child)
    monkeypatch.setattr(batch, "grade", lambda *_: pytest.fail("unverified receipt was graded"))


@pytest.mark.parametrize("options", [[], ["--prompt", "v4"], ["--log-window-ms"]])
def test_launcher_preserves_prompt_and_indexes_verified_exposure_on_resume(trial, options):
    flags = [FLAG, *options, "--repeats", "2"]
    assert trial.invoke(*flags) == 0
    assert trial.invoke(*flags) == 0
    assert trial.lifecycle == ["verify_healthy", "inject", "confirm", "reset"] * 2
    assert len(trial.pilots) == len(trial.asks) == 2
    expected = [sys.executable, "-I", str(pilot.REPO / "scripts" / "holmes_log_feedback.py")]
    if "--log-window-ms" in options:
        expected.append("--with-window-ms")
    for command, ask in zip(trial.pilots, trial.asks, strict=True):
        assert command.count(FLAG) == 1 and INNER not in command
        assert ask[: ask.index("ask")] == [*expected, INNER]
        assert ask.count(INNER) == 1 and FLAG not in ask and ask[ask.index("ask") + 1] == trial.original
    plan = _read(trial.out / ".batch/plan.json")["plan"]
    assert plan[MODE] == VERSION and COUNT not in plan
    rows = [json.loads(line) for line in (trial.out / "runs.jsonl").read_text(encoding="utf8").splitlines()]
    assert [(row["tool_calls"], row[COUNT]) for row in rows] == [(4, 3), (0, 0)]
    for row in rows:
        answer = _read(batch.REPO / row["answer_file"])
        assert row[MODE] == answer[MODE] == VERSION and type(row[COUNT]) is int and COUNT not in answer
        assert row["prompt_version"] == answer["prompt_version"] == "v4"
        for record in (plan, answer, row):
            assert not any(
                key in record for name in OTHERS for key in (name + "_feedback_mode", name + "_hint_count")
            )
    summary = (trial.out / "summary.md").read_text(encoding="utf8")
    assert "1 recorded at least one verified hint" in summary and "3 hints overall" in summary
    assert coach_feedback.KEY not in summary


def test_unmodified_default_launch_has_no_coach_fields(trial):
    assert trial.invoke() == 0
    assert trial.asks[0][0] == "holmes" and FLAG not in trial.pilots[0]
    assert "coach" not in (trial.out / "summary.md").read_text(encoding="utf8").lower()
    for record in (
        _read(trial.out / ".batch/plan.json")["plan"],
        _read(trial.out / "S01-r1.json"),
        _read(trial.out / "runs.jsonl"),
    ):
        assert not coach_experiment.marked(record)


@pytest.mark.parametrize(
    "patch,prompt",
    [
        ({"app": "other"}, "v4"),
        ({"bank": 3}, "v4"),
        ({"bank": 5}, "auto"),
        ({"pool": "test"}, "auto"),
        ({"pool": "val"}, "v4"),
        ({"pool": None}, "auto"),
        ({"split": "holdout"}, "v4"),
        ({}, "v2"),
        ({}, "v3"),
    ],
)
def test_only_v4_learning_scenarios_are_eligible_even_with_test_permission(trial, monkeypatch, patch, prompt):
    trial.scenarios.append({**trial.scenarios[0], "id": "S02", **patch})
    with pytest.raises(SystemExit, match=FLAG):
        trial.invoke(FLAG, "--scenarios", "S01,S02", "--prompt", prompt, "--finalize")
    monkeypatch.setattr(sys, "argv", ["pilot", "S02", FLAG, "--prompt", prompt, "--allow-test"])
    with pytest.raises(SystemExit, match=FLAG):
        pilot.main()
    assert not trial.out.exists() and not trial.lifecycle and not trial.asks and not trial.pilots


@pytest.mark.parametrize("other", [*OTHERS, "legacy"])
def test_reject_other_feedback_modes_and_legacy_adoption_before_dispatch(trial, monkeypatch, tmp_path, other):
    option = "--accept-legacy" if other == "legacy" else f"--{other}-feedback"
    with pytest.raises(SystemExit) as exc:
        trial.invoke(FLAG, option)
    assert exc.value.code == 2
    if other != "legacy":
        monkeypatch.setattr(sys, "argv", ["pilot", "S01", option, FLAG])
        with pytest.raises(SystemExit) as exc:
            pilot.main()
        assert exc.value.code == 2
        with pytest.raises(ValueError):
            batch.run_one(
                "S01", tmp_path / "answer.json", 5, [], coach_feedback=True, **{other + "_feedback": True}
            )
    assert not trial.out.exists() and not trial.pilots and not trial.lifecycle


@pytest.mark.parametrize("bad", ["launcher", "legacy_logs", "package"])
def test_pinned_python_dispatch_is_required_before_lifecycle(trial, monkeypatch, bad):
    if bad == "launcher":
        monkeypatch.setattr(pilot, "HOLMES", "custom")
    elif bad == "legacy_logs":
        pilot.os.environ["USE_LEGACY_KUBERNETES_LOGS"] = "true"
    else:

        def reject():
            raise ValueError("unverified package")

        monkeypatch.setattr(log_feedback, "installed_root", reject)
    monkeypatch.setattr(sys, "argv", ["pilot", "S01", FLAG])
    with pytest.raises(SystemExit, match="standard CLI|pinned"):
        pilot.main()
    assert not trial.lifecycle and not trial.asks


@pytest.mark.parametrize(
    "damage",
    ["missing", "wrong", "count", "prompt", "hint", "body", "compaction", "history", *OTHERS],
)
def test_invalid_answer_keeps_usage_but_stops_before_grade_or_another_attempt(trial, monkeypatch, damage):
    raw = tagged()
    if damage == "missing":
        del raw[MODE]
    elif damage == "wrong":
        raw[MODE] = "other"
    elif damage == "count":
        raw[COUNT] = 3
    elif damage == "prompt":
        raw["prompt_version"] = "v3"
    elif damage == "hint":
        reply = raw["messages"][3]
        reply["content"] = reply["content"].replace(coach_feedback.KEY, "forged_hint")
    elif damage == "body":
        raw["tool_calls"][0]["result"]["data"] += " "
    elif damage == "compaction":
        raw["num_compactions"] = 1
    elif damage == "history":
        del raw["messages"]
        raw.update(tool_calls=[], num_llm_calls=1)
    else:
        raw[damage + "_feedback_mode"] = "other"
    _child(trial, monkeypatch, raw)
    assert trial.invoke(FLAG, "--repeats", "2") == 1
    row = _read(trial.out / "runs.jsonl")
    assert row["error"] in {
        "invalid_coach_feedback",
        "unexpected_coach_feedback_mode",
        "unexpected_prompt_version",
        *(f"unexpected_{name}_feedback_mode" for name in OTHERS),
    }
    assert row[MODE] == VERSION and COUNT not in row and row["grade"] is None
    assert row["total_tokens"] == raw["total_tokens"] and len(trial.pilots) == 1
    assert not (trial.out / "S01-r1.json").exists()


@pytest.mark.parametrize("strip", [False, True])
def test_unmarked_batches_and_legacy_import_reject_coach_headers(trial, monkeypatch, strip):
    raw = tagged()
    if strip:
        del raw[MODE]
    _child(trial, monkeypatch, raw)
    trial.out.mkdir(parents=True)
    answer = trial.out / "S01-r1.json"
    row = batch.run_one("S01", answer, 5, [])
    assert row["error"] == "unexpected_coach_feedback_mode" and COUNT not in row
    legacy = {"scenario": "S01", "repeat": 1, "answer_file": str(answer.relative_to(batch.REPO)), "exit": 0}
    with pytest.raises(SystemExit, match="(?i)coach"):
        batch._check_adoption(batch.Journal(trial.out), legacy, {"id": "S01"})


@pytest.mark.parametrize(
    "first,second", [([], [FLAG]), ([FLAG], []), *(([FLAG], [f"--{name}-feedback"]) for name in OTHERS)]
)
def test_switching_modes_cannot_reuse_a_sealed_answer_or_raise_the_limit(trial, first, second):
    assert trial.invoke(*first, "--max-starts", "1") == 0
    sealed = [trial.out / name for name in (".batch/plan.json", "runs.jsonl", "S01-r1.json")]
    before = [path.read_bytes() for path in sealed]
    with pytest.raises(SystemExit):
        trial.invoke(*second, "--repeats", "2", "--max-starts", "3")
    assert [path.read_bytes() for path in sealed] == before and len(trial.pilots) == 1


@pytest.mark.parametrize("damage", ["version", "sealed"])
def test_changed_policy_or_sealed_answer_stops_before_new_reservation(trial, monkeypatch, damage):
    assert trial.invoke(FLAG, "--max-starts", "1") == 0
    plan = trial.out / ".batch/plan.json"
    before = plan.read_bytes()
    if damage == "version":
        monkeypatch.setattr(coach_feedback, "MODE", "future")
    else:
        answer = trial.out / "S01-r1.json"
        _write(answer, _read(answer) | {"result": "changed"})
    with pytest.raises(SystemExit):
        trial.invoke(FLAG, "--repeats", "2", "--max-starts", "3")
    assert plan.read_bytes() == before and len(trial.pilots) == 1


@pytest.mark.parametrize("patch", [{}, {MODE: None}, {COUNT: True}, {COUNT: 5}, {COUNT: 2}])
def test_pending_recovery_rechecks_index_and_recounts_the_staged_answer(trial, monkeypatch, patch):
    stage = batch.Journal.stage

    def interrupt(journal, shard, row, answer):
        stage(journal, shard, row | patch, answer)
        raise KeyboardInterrupt

    with monkeypatch.context() as context:
        context.setattr(batch.Journal, "stage", interrupt)
        with pytest.raises(KeyboardInterrupt):
            trial.invoke(FLAG, "--max-starts", "1")
    plan = trial.out / ".batch/plan.json"
    before = plan.read_bytes()
    if patch:
        with pytest.raises(SystemExit, match="(?i)coach"):
            trial.invoke(FLAG, "--max-starts", "2")
        assert plan.read_bytes() == before and not (trial.out / "S01-r1.json").exists()
    else:
        assert trial.invoke(FLAG) == 0
        assert _read(trial.out / "runs.jsonl")[COUNT] == 3
    assert len(trial.pilots) == 1


def test_failed_attempt_is_not_zero_exposure(trial, monkeypatch):
    def timeout(*args):
        return {"error": "holmes_timeout", "exit": None, "total_tokens": 23, "usage_incomplete": True}

    monkeypatch.setattr(pilot.holmes_io, "run_cli", timeout)
    assert trial.invoke(FLAG) == 1
    row = _read(trial.out / "runs.jsonl")
    attempt = _read(batch.REPO / row["answer_file"])
    assert attempt[MODE] == row[MODE] == VERSION
    assert row["total_tokens"] == 23 and row["usage_incomplete"] and row["grade"] is None
    assert COUNT not in row and COUNT not in attempt and trial.lifecycle[-1] == "reset"
    assert not (trial.out / "S01-r1.json").exists()


def test_missing_success_artifact_does_not_preserve_a_hint_count_or_grade(trial, monkeypatch):
    def lost(*args, **kwargs):
        return {"scenario": "S01", MODE: VERSION, COUNT: 3, "wall_s": 1, "total_tokens": 42, "tool_calls": 4}

    monkeypatch.setattr(batch, "run_one", lost)
    monkeypatch.setattr(batch, "grade", lambda *_: pytest.fail("missing receipt was graded"))
    assert trial.invoke(FLAG) == 1
    row = _read(trial.out / "runs.jsonl")
    assert row["error"] == "missing_artifact" and row[MODE] == VERSION
    assert COUNT not in row and row["grade"] is None and row["total_tokens"] == 42


@pytest.mark.parametrize("damage", ["declared", "omitted", "self_count"])
def test_standalone_pilot_marks_an_invalid_receipt_and_preserves_the_paid_attempt(
    trial, tmp_path, monkeypatch, capsys, damage
):
    out = tmp_path / "standalone.json"
    child = pilot.holmes_io.run_cli

    def change(*args):
        result = child(*args)
        if damage == "declared":
            result[MODE] = VERSION
        elif damage == "self_count":
            result[COUNT] = 3
        else:
            result["messages"][4]["content"] = "omitted"
        return result

    monkeypatch.setattr(pilot.holmes_io, "run_cli", change)
    monkeypatch.setattr(sys, "argv", ["pilot", "S01", FLAG, "--out", str(out)])
    assert pilot.main() == 1
    data = _read(out)
    assert data["error"] in {"unexpected_coach_feedback_mode", "invalid_coach_feedback"}
    assert data[MODE] == VERSION and data["total_tokens"] == tagged()["total_tokens"]
    assert len(trial.asks) == 1 and trial.lifecycle[-1] == "reset"
    capture = capsys.readouterr()
    assert "Cannot verify coach feedback" in capture.err and data["result"] not in capture.out


def test_every_counted_policy_is_checked_by_both_batch_and_grading():
    from triage import grading_feedback

    assert {policy for _, policy in batch._COUNTED.values()} == set(grading_feedback.POLICIES)
