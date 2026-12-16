"""Exercise both CLI parsers, result hand-off and journal without executing a child."""

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import test_holmes_io
import test_v4_inputs

from scripts import holmes_batch as batch
from scripts import holmes_pilot as pilot
from triage import lifecycle, log_feedback, log_precision

stub_pilot = test_holmes_io.stub_pilot
FEEDBACK = "--log-feedback"
WINDOW = "--log-window-ms"


@pytest.fixture
def experiment(stub_pilot, tmp_path, monkeypatch):
    test_v4_inputs.write_inputs(tmp_path, network_ids=(), noise=False)
    monkeypatch.setattr(lifecycle, "REPO", tmp_path)
    monkeypatch.setattr(lifecycle, "AMBIENT_MANIFEST", tmp_path / test_v4_inputs.AMBIENT)
    history = SimpleNamespace(
        preflight=[],
        pilots=[],
        asks=[],
        lifecycle=stub_pilot,
        out=tmp_path / "results/holmes_batch/unit",
    )
    for module in (pilot, batch):
        monkeypatch.setattr(module, "os", SimpleNamespace(environ={}))
    monkeypatch.setattr(pilot, "HOLMES", "holmes")
    monkeypatch.setattr(pilot, "REPO", tmp_path)
    monkeypatch.setattr(log_feedback, "installed_root", lambda: history.preflight.append(FEEDBACK))
    monkeypatch.setattr(log_precision, "installed_root", lambda: history.preflight.append(WINDOW))
    monkeypatch.setattr(batch.experiment_identity, "model_name", lambda repo: "synthetic")
    monkeypatch.setattr(batch, "load_scenarios", pilot.load_scenarios)
    monkeypatch.setattr(batch, "grade", lambda *_: {"auto_correct": False})

    def ask(cmd, env, path):
        history.asks.append(cmd)
        return {"result": "synthetic", "total_tokens": 17, "num_llm_calls": 1}

    def child(cmd, **kwargs):
        history.pilots.append(cmd)
        with monkeypatch.context() as patch:
            patch.setattr(sys, "argv", cmd[1:])
            return subprocess.CompletedProcess(cmd, pilot.main())

    def invoke(*flags):
        monkeypatch.setattr(
            sys, "argv", ["batch", "--scenarios", "S01", "--repeats", "1", "--tag", "unit", *flags]
        )
        return batch.main()

    monkeypatch.setattr(pilot.holmes_io, "run_cli", ask)
    monkeypatch.setattr(subprocess, "run", child)
    history.invoke = invoke
    return history


@pytest.mark.parametrize("window", [False, True])
@pytest.mark.parametrize("feedback", [False, True])
def test_launchers_metadata_and_resume_preserve_existing_plans(experiment, window, feedback):
    trial = experiment
    flags = ([WINDOW] if window else []) + ([FEEDBACK] if feedback else [])
    assert trial.invoke(*flags) == 0
    assert trial.invoke(*flags) == 0
    assert trial.lifecycle == ["verify_healthy", "inject", "confirm", "reset"]
    assert trial.preflight == flags
    [pilot_cmd] = trial.pilots
    assert [s for s in pilot_cmd if s in (WINDOW, FEEDBACK)] == flags
    [cmd] = trial.asks
    expected = ["holmes"]
    if flags:
        launcher = "holmes_log_feedback.py" if feedback else "holmes_log_ms.py"
        expected = [sys.executable, "-I", str(pilot.REPO / "scripts" / launcher)]
    if window and feedback:
        expected.append("--with-window-ms")
    assert cmd[: cmd.index("ask")] == expected
    assert not set(cmd[cmd.index("ask") :]).intersection({WINDOW, FEEDBACK, "--with-window-ms"})

    plan = json.loads((trial.out / ".batch/plan.json").read_bytes())["plan"]
    marker = {"log_feedback_mode": "argument-hint-v1"} if feedback else {}
    assert plan == {
        "frame": "prod",
        "metrics": False,
        "skills": "",
        "prompt": "auto",
        "max_steps": 25,
        "noise": "none",
        "ids": ["S01"],
        "shards": 1,
        **batch.experiment_identity.identity(batch.REPO, "", "synthetic"),
        "log_window_mode": "fixed-ms-v1" if window else "upstream",
        **marker,
    }
    if window:
        marker["log_window_mode"] = "fixed-ms-v1"
    for name in ("S01-r1.json", "runs.jsonl"):
        result = json.loads((trial.out / name).read_bytes())
        assert {k: v for k, v in result.items() if k.startswith("log_")} == marker
        assert result["total_tokens"] == 17

    # Changing either option under this tag must fail before another pilot starts.
    for flag in (WINDOW, FEEDBACK):
        with pytest.raises(SystemExit, match="parameters changed"):
            trial.invoke(*sorted(set(flags) ^ {flag}), "--repeats", "2")
    assert len(trial.pilots) == 1


@pytest.mark.parametrize("binary,legacy", [("custom", "false"), ("holmes", "1"), ("holmes", "unknown")])
def test_feedback_needs_standard_launcher_and_python_logs(experiment, monkeypatch, binary, legacy):
    monkeypatch.setattr(pilot, "HOLMES", binary)
    pilot.os.environ["USE_LEGACY_KUBERNETES_LOGS"] = legacy
    monkeypatch.setattr(sys, "argv", ["pilot", "S01", FEEDBACK])
    with pytest.raises(SystemExit, match="standard CLI"):
        pilot.main()
    assert not experiment.lifecycle and not experiment.asks and not experiment.preflight


@pytest.mark.parametrize("bad", [log_precision, log_feedback])
def test_combined_preflight_failure_precedes_injection(experiment, bad, monkeypatch):
    def fail():
        raise ValueError("unexpected package")

    monkeypatch.setattr(bad, "installed_root", fail)
    monkeypatch.setattr(sys, "argv", ["pilot", "S01", FEEDBACK, WINDOW])
    with pytest.raises(SystemExit, match="pinned"):
        pilot.main()
    assert not experiment.lifecycle and not experiment.asks


def test_feedback_revision_change_requires_a_new_tag_even_with_the_same_flags(experiment, monkeypatch):
    assert experiment.invoke(FEEDBACK) == 0
    monkeypatch.setattr(log_feedback, "MODE", "synthetic-future-version")
    with pytest.raises(SystemExit, match="parameters changed"):
        experiment.invoke(FEEDBACK, "--repeats", "2")
    assert len(experiment.pilots) == 1


def test_feedback_failure_keeps_counters_without_publishing_an_answer(experiment, monkeypatch):
    def failed(cmd, env, path):
        return {"error": "holmes_timeout", "exit": None, "total_tokens": 12, "usage_incomplete": True}

    monkeypatch.setattr(pilot.holmes_io, "run_cli", failed)
    assert experiment.invoke(FEEDBACK) == 1
    row = json.loads((experiment.out / "runs.jsonl").read_bytes())
    attempt = json.loads((batch.REPO / row["answer_file"]).read_bytes())
    assert attempt["log_feedback_mode"] == "argument-hint-v1"
    assert row["usage_incomplete"] and row["total_tokens"] == 12 and row["grade"] is None
    assert not (experiment.out / "S01-r1.json").exists()
    assert experiment.lifecycle[-1] == "reset"


@pytest.mark.parametrize("selected,stored", [(True, None), (True, "other"), (False, "argument-hint-v1")])
def test_wrong_feedback_artifact_keeps_usage_and_stops_the_batch(
    experiment, monkeypatch, selected, stored
):
    def wrong(cmd, **kwargs):
        experiment.pilots.append(cmd)
        data = {"result": "unrelated", "total_tokens": 42}
        if stored:
            data["log_feedback_mode"] = stored
        Path(cmd[cmd.index("--out") + 1]).write_text(json.dumps(data), encoding="utf8")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", wrong)
    flags = [FEEDBACK] if selected else []
    assert experiment.invoke(*flags, "--repeats", "2") == 1
    result = json.loads((experiment.out / "runs.jsonl").read_bytes())
    assert result["error"] == "unexpected_log_feedback_mode"
    assert result["total_tokens"] == 42 and result["grade"] is None
    assert not (experiment.out / "S01-r1.json").exists()
    with pytest.raises(SystemExit, match="interrupted"):
        experiment.invoke(*flags, "--repeats", "2")
    assert len(experiment.pilots) == 1


def test_feedback_cannot_adopt_unregistered_results_or_claim_them_as_completed(experiment):
    out = experiment.out
    out.mkdir(parents=True)
    (out / "runs.jsonl").write_text('{"scenario":"S01","repeat":1}' + "\n", encoding="utf8")
    with pytest.raises(SystemExit, match="new tag"):
        experiment.invoke(FEEDBACK)
    with pytest.raises(SystemExit) as exc:
        experiment.invoke(FEEDBACK, "--accept-legacy")
    assert exc.value.code == 2
    assert not (out / ".batch/plan.json").exists()
    assert not experiment.pilots
