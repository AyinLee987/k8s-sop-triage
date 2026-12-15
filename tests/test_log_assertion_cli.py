"""Both CLI boundaries run in memory with synthetic scenarios, no child or live tools."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
import test_log_feedback_cli as stubs

from scripts import holmes_batch as batch
from scripts import holmes_pilot as pilot
from triage import log_assertions, log_feedback

stub_pilot, experiment = stubs.stub_pilot, stubs.experiment
FLAG = "--log-assertions"
FIELD = "log_assertion_mode"


@pytest.fixture
def trial(experiment, monkeypatch):
    scenario, = pilot.load_scenarios()
    scenario.update(app="boutique", bank=4, pool="learn", split="dev")
    experiment.scenarios = [scenario]
    for module in (batch, pilot):
        monkeypatch.setattr(module, "load_scenarios", lambda **kw: experiment.scenarios)
    from types import SimpleNamespace

    from triage.kube import KubeResult

    fake = SimpleNamespace(_run=lambda *_: KubeResult(True, ""))
    obs = pilot.remediate.observe(fake, "start", min_seconds=45, max_seconds=45, sleep=lambda _: None)
    monkeypatch.setattr(pilot.remediate, "observe", lambda *_args, **kw: obs)
    monkeypatch.setattr(pilot, "holmes_overrides", lambda version: ({}, ["--system-prompt-additions", "test"]))
    experiment.original = pilot.build_prompt(scenario, "test", "prod", obs, "v4")
    return experiment


@pytest.mark.parametrize("flags", [
    [], [FLAG], [FLAG, "--prompt", "v4"], [FLAG, stubs.FEEDBACK], [FLAG, stubs.FEEDBACK, stubs.WINDOW],
])
def test_prompt_only_change_for_learning_preserves_launcher_and_batch_identity(trial, flags):
    enabled = FLAG in flags
    assert trial.invoke(*flags) == trial.invoke(*flags) == 0
    assert trial.lifecycle == ["verify_healthy", "inject", "confirm", "reset"]
    pilot_cmd, = trial.pilots
    ask, = trial.asks
    assert pilot_cmd.count(FLAG) == int(enabled) and FLAG not in ask
    assert trial.preflight == [flag for flag in (stubs.WINDOW, stubs.FEEDBACK) if flag in flags]
    expected = ["holmes"]
    if stubs.FEEDBACK in flags:
        expected = [sys.executable, "-I", str(pilot.REPO / "scripts" / "holmes_log_feedback.py")]
        if stubs.WINDOW in flags:
            expected.append("--with-window-ms")
    assert ask[:ask.index("ask")] == expected
    artifact = json.loads((trial.out / "S01-r1.json").read_bytes())
    row = json.loads((trial.out / "runs.jsonl").read_bytes())
    settings = json.loads((trial.out / ".batch/plan.json").read_bytes())["plan"]
    extra = "\n\n" + log_assertions.INSTRUCTION if enabled else ""
    assert artifact["prompt"] == ask[ask.index("ask") + 1] == trial.original + extra
    assert trial.original.endswith(pilot.FORMAT_V4) and log_assertions.INSTRUCTION not in trial.original
    assert ask[ask.index("--system-prompt-additions") + 1] == "test"
    for stored in (artifact, row, settings):
        assert (FIELD in stored) == enabled
        assert stored.get(FIELD) == ("visible-none-v1" if enabled else None)
        assert stored.get("log_feedback_mode") == (log_feedback.MODE if stubs.FEEDBACK in flags else None)
    # Even additional repeats cannot mix assertion and ordinary results.
    other = [f for f in flags if f != FLAG] if enabled else [FLAG]
    with pytest.raises(SystemExit, match="parameters changed"):
        trial.invoke(*other, "--repeats", "2")
    assert len(trial.asks) == len(trial.pilots) == 1


@pytest.mark.parametrize("patch,prompt", [
    ({"app": "other"}, "v4"), ({"bank": 3}, "v4"), ({"bank": 5}, "auto"),
    ({"pool": "val"}, "auto"), ({"pool": "test"}, "v4"), ({"pool": None}, "v4"),
    ({"split": "holdout"}, "auto"), ({}, "v2"), ({}, "v3"),
])
def test_bad_member_refused_even_with_holdout_permission_and_before_any_start(trial, monkeypatch, patch, prompt):
    trial.scenarios.append({**trial.scenarios[0], "id": "S02", **patch})
    with pytest.raises(SystemExit, match=FLAG):
        trial.invoke(FLAG, "--finalize", "--prompt", prompt, "--scenarios", "S01,S02")
    assert not trial.out.exists() and not trial.pilots
    monkeypatch.setattr(sys, "argv", ["pilot", "S02", FLAG, "--prompt", prompt, "--allow-test"])
    monkeypatch.setattr(pilot, "KubectlRunner", lambda **kw: pytest.fail("unexpected cluster setup"))
    with pytest.raises(SystemExit, match=FLAG):
        pilot.main()
    assert not trial.asks and not trial.lifecycle


def test_revision_and_legacy_guards(trial, monkeypatch):
    trial.out.mkdir(parents=True)
    index = trial.out / "runs.jsonl"
    index.write_text('{"scenario":"S01","repeat":1}\n', encoding="utf8")
    with pytest.raises(SystemExit, match="new tag"):
        trial.invoke(FLAG)
    with pytest.raises(SystemExit) as exc:
        trial.invoke(FLAG, "--accept-legacy")
    assert exc.value.code == 2 and not trial.pilots
    assert not (trial.out / ".batch/plan.json").exists()
    index.unlink()
    assert trial.invoke(FLAG) == 0
    monkeypatch.setattr(log_assertions, "MODE", "future-version")
    with pytest.raises(SystemExit, match="parameters changed"):
        trial.invoke(FLAG, "--repeats", "2")
    assert len(trial.asks) == 1


@pytest.mark.parametrize("enabled,mode,version", [
    (True, None, "v4"), (True, "other", "v4"), (False, log_assertions.MODE, "v4"),
    (True, log_assertions.MODE, "v3"),
])
def test_receipt_mismatch_preserves_counters_stops_and_never_grades(trial, monkeypatch, enabled, mode, version):
    def wrong(cmd, **kwargs):
        trial.pilots.append(cmd)
        data = {"result": "synthetic", "total_tokens": 23, "prompt_version": version}
        if mode:
            data[FIELD] = mode
        Path(cmd[cmd.index("--out") + 1]).write_text(json.dumps(data), encoding="utf8")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", wrong)
    monkeypatch.setattr(batch, "grade", lambda *_: pytest.fail("unverified answer"))
    flags = [FLAG] if enabled else []
    assert trial.invoke(*flags, "--repeats", "2") == 1
    row = json.loads((trial.out / "runs.jsonl").read_bytes())
    assert row["error"] == ("unexpected_prompt_version" if version != "v4" else "unexpected_log_assertion_mode")
    assert row["total_tokens"] == 23 and row["grade"] is None and len(trial.pilots) == 1
    assert not (trial.out / "S01-r1.json").exists()


def test_failed_attempt_saves_prompt_mode_and_cleanup_still_runs(trial, monkeypatch):
    def failed(cmd, env, path):
        return {"error": "holmes_timeout", "exit": None, "total_tokens": 19, "usage_incomplete": True}

    monkeypatch.setattr(pilot.holmes_io, "run_cli", failed)
    assert trial.invoke(FLAG) == 1
    row = json.loads((trial.out / "runs.jsonl").read_bytes())
    attempt = json.loads((batch.REPO / row["answer_file"]).read_bytes())
    assert attempt[FIELD] == log_assertions.MODE
    assert row["total_tokens"] == 19 and row["usage_incomplete"] and row["grade"] is None
    assert trial.lifecycle[-1] == "reset"
