"""Synthetic pilot and batch runs. No cluster, provider, user settings or scenario files."""

import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_frontend_failures import CHECKOUT, SECRET, done, text, trace

import triage
from scripts import holmes_batch as batch
from scripts import holmes_pilot as pilot
from triage import sample_match
from triage.remediate import observe
from triage.reviewer import digest

SUMMARY_WARNING = "Sample summary unavailable."
PRIVATE = "in-memory-only"
ANSWER = {"result": '{"root_causes":[]}', "num_llm_calls": 1, "total_tokens": 23, "exit": 0}


@pytest.fixture
def run(tmp_path, monkeypatch):
    case = {
        "id": "synthetic",
        "symptom": "slow",
        "app": "boutique",
        "answer": {"object": {}, "cause_category": "test"},
    }
    lc = SimpleNamespace(ns="boutique", confirm_since="confirmed")
    state = SimpleNamespace(
        events=[],
        observations=[],
        commands=[],
        published=[],
        case=case,
        summary_dir=tmp_path / "summary folder",
        observation={"seconds": 90, "requests": 0},
        sample={PRIVATE: object()},
        response=ANSWER,
        reset="ok",
        failure=None,
    )
    for name in ("verify_healthy", "inject", "confirm"):
        setattr(lc, name, lambda *_, stage=name: state.events.append(stage))

    def reset(_, log, noises):
        state.events.append("reset")
        if state.reset == "raise":
            raise RuntimeError("reset failed")
        log.add("reset", state.reset == "ok")

    def observe(world, since, **window):
        assert world is lc
        state.observations.append((since, window))
        return state.observation

    def sample(*args, **kwargs):
        state.events.append("sample")
        return observe(*args, **kwargs), state.sample

    def cli(cmd, env, path):
        state.events.append("ask")
        state.commands.append((cmd, env))
        return dict(state.response)

    def publish(folder, data, sample):
        state.events.append("publish")
        state.published.append((folder, data, sample, state.out.read_bytes()))
        if state.failure:
            raise state.failure

    def invoke(name, enabled=True):
        state.out = tmp_path / name
        argv = ["pilot", "synthetic", "--out", str(state.out)]
        if enabled:
            argv += ["--sample-dir", str(state.summary_dir)]
        monkeypatch.setattr(sys, "argv", argv)
        return pilot.main()

    lc.reset = reset
    sampler = SimpleNamespace(observe=sample, publish=publish)
    monkeypatch.setattr(triage, "sample_match", sampler, raising=False)
    monkeypatch.setattr(pilot.remediate, "observe", observe)
    monkeypatch.setattr(pilot, "os", SimpleNamespace(environ={}))
    monkeypatch.setattr(
        pilot,
        "time",
        SimpleNamespace(
            strftime=time.strftime,
            gmtime=time.gmtime,
            monotonic=lambda: 1,
            time=lambda: 150,
            sleep=lambda delay: state.events.append(delay),
        ),
    )
    monkeypatch.setattr(pilot, "OUT", tmp_path)
    monkeypatch.setattr(pilot, "load_dotenv", lambda: None)
    monkeypatch.setattr(pilot, "load_scenarios", lambda **_: [case])
    monkeypatch.setattr(pilot, "make_lifecycle", lambda *_: lc)
    monkeypatch.setattr(pilot, "KubectlRunner", lambda **_: None)
    monkeypatch.setattr(pilot, "cfg", lambda *_: "unused")
    monkeypatch.setattr(pilot, "path_cfg", lambda *_: "unused")
    monkeypatch.setattr(pilot.holmes_io, "run_cli", cli)
    state.invoke = invoke
    return state


@pytest.mark.parametrize("delay", [0, 30])
def test_sampling_preserves_observation_prompt_and_saved_answer(run, delay, capsys):
    run.case["investigate_after_s"] = delay
    assert run.invoke("plain.json", enabled=False) == 0
    original = run.out.read_bytes()
    assert "sample" not in run.events and not run.published and not capsys.readouterr().err
    assert run.invoke("sampled.json") == 0
    expected = (
        ("1970-01-01T00:00:00Z", {"min_seconds": 15, "max_seconds": 90, "span_from_since": True})
        if delay
        else ("confirmed", {"min_seconds": 45, "max_seconds": 120})
    )
    assert run.observations == [expected, expected]
    assert run.commands[0] == run.commands[1]
    assert run.events[-4:] == ["sample", "ask", "reset", "publish"]
    [(folder, data, sample, saved)] = run.published
    assert folder == run.summary_dir and sample is run.sample
    assert original == saved == run.out.read_bytes()
    assert data == json.loads(saved) and data["before"] == run.observation
    assert not capsys.readouterr().err


@pytest.mark.parametrize("mode", ["missing", "other_app", "reset_logged", "partial", "collision", "unexpected"])
def test_sample_unavailable_is_nonfatal_and_redacted(run, capsys, mode):
    if mode == "missing":
        run.sample = None
    elif mode == "other_app":
        run.case["app"] = "other"
    elif mode == "reset_logged":
        run.reset = "failed"
    else:
        run.failure = {"partial": ValueError, "collision": FileExistsError, "unexpected": RuntimeError}[mode](
            PRIVATE
        )
    assert run.invoke("result.json") == 0
    assert len(run.commands) == run.events.count("reset") == 1
    assert len(run.observations) == (0 if mode == "other_app" else 1)
    assert len(run.published) == int(run.failure is not None)
    assert capsys.readouterr().err.strip() == SUMMARY_WARNING
    result = json.loads(run.out.read_bytes())
    assert all(result[k] == value for k, value in ANSWER.items())


def test_failed_answer_or_reset_never_publishes_or_repeats(run):
    run.response = {"error": "holmes_timeout", "exit": None, "total_tokens": 7}
    assert run.invoke("failed.json") == 124
    assert json.loads(run.out.read_bytes())["total_tokens"] == 7
    run.response, run.reset = ANSWER, "raise"
    with pytest.raises(RuntimeError, match="reset failed"):
        run.invoke("reset.json")
    saved = run.out.read_bytes()
    assert json.loads(saved)["total_tokens"] == 23
    with pytest.raises(SystemExit, match="already exists"):
        run.invoke("reset.json")
    assert saved == run.out.read_bytes()
    assert len(run.commands) == run.events.count("reset") == 2 and not run.published


def test_answer_write_error_still_resets_without_publishing(run, monkeypatch):
    def fail(*_):
        raise OSError("write failed")

    monkeypatch.setattr(pilot.holmes_io, "write_atomic", fail)
    with pytest.raises(OSError, match="write failed"):
        run.invoke("missing.json")
    assert run.events[-2:] == ["ask", "reset"]
    assert not run.out.exists() and not run.published


def test_real_sampler_matches_visible_rows_without_saving_the_unseen_request(run, monkeypatch, capsys):
    fields = {
        "http.req.method": "POST",
        "http.req.path": CHECKOUT,
        "http.resp.status": 200,
        "http.resp.took_ms": 210,
    }
    rows = [done(i, **fields) for i in range(2)]
    rows[1]["http.req.id"] = PRIVATE

    def measure(world, since, **window):
        world._run = lambda *_: SimpleNamespace(ok=True, stdout=text(rows))
        return observe(world, since, sleep=lambda _: None, **window)

    def ask(cmd, env, path):
        raw = trace(rows[:1])
        raw["messages"].insert(0, {"role": "user", "content": cmd[2]})
        raw["messages"][-1]["content"] = ANSWER["result"]
        return {**raw, **ANSWER}

    monkeypatch.setattr(triage, "sample_match", sample_match)
    monkeypatch.setattr(pilot.remediate, "observe", measure)
    monkeypatch.setattr(pilot.holmes_io, "run_cli", ask)
    assert run.invoke("first.json") == 0
    saved = run.out.read_bytes()
    folder = run.summary_dir / digest(json.loads(saved))
    report = (folder / "sample.json").read_bytes()
    note = (folder / "sample.md").read_bytes()
    assert json.loads(report)["matched"] == json.loads(report)["unconfirmed"] == 1
    assert PRIVATE.encode() not in saved + report + note and SECRET.encode() not in report + note
    assert not capsys.readouterr().err
    assert run.invoke("duplicate.json") == 0
    assert capsys.readouterr().err.strip() == SUMMARY_WARNING
    assert run.out.read_bytes() == saved and (folder / "sample.json").read_bytes() == report


@pytest.mark.parametrize("enabled", [False, True])
def test_batch_only_forwards_explicit_directory_and_resumes_without_another_start(
    tmp_path, monkeypatch, enabled
):
    calls = []
    samples = tmp_path / "sample destination"

    def child(cmd, **kwargs):
        calls.append(cmd)
        Path(cmd[cmd.index("--out") + 1]).write_text(json.dumps(ANSWER), encoding="utf8")
        return SimpleNamespace(returncode=0)

    def invoke(with_samples):
        argv = ["batch", "--scenarios", "X", "--tag", "unit", "--repeats", "1", "--max-starts", "1"]
        if with_samples:
            argv += ["--sample-dir", str(samples)]
        monkeypatch.setattr(sys, "argv", argv)
        return batch.main()

    monkeypatch.setattr(batch, "REPO", tmp_path)
    monkeypatch.setattr(batch, "os", SimpleNamespace(environ={}))
    monkeypatch.setattr(batch, "load_scenarios", lambda **_: [{"id": "X", "answer": {}}])
    monkeypatch.setattr(batch.experiment_identity, "model_name", lambda _: "synthetic")
    monkeypatch.setattr(batch, "grade", lambda *_: {"auto_correct": False})
    monkeypatch.setattr(batch.subprocess, "run", child)
    assert invoke(enabled) == 0
    assert invoke(not enabled) == 0
    [cmd] = calls
    if enabled:
        assert cmd[cmd.index("--sample-dir") + 1] == str(samples)
    else:
        assert "--sample-dir" not in cmd
    folder = tmp_path / "results/holmes_batch/unit"
    row = json.loads((folder / "runs.jsonl").read_bytes())
    assert row["num_llm_calls"] == 1 and row["total_tokens"] == 23
    assert json.loads((folder / "X-r1.json").read_bytes()) == ANSWER
    for path in [folder / ".batch/plan.json", folder / "runs.jsonl"]:
        assert samples.name not in path.read_text(encoding="utf8")


def test_batch_discards_raw_sample_failure_and_never_requests_another_investigation(
    tmp_path, monkeypatch, capsys
):
    commands = []

    def completed(cmd, **kwargs):
        commands.append(cmd)
        Path(cmd[cmd.index("--out") + 1]).write_text(json.dumps(ANSWER), encoding="utf8")
        return SimpleNamespace(returncode=0)

    def unavailable(*_):
        raise RuntimeError(PRIVATE)

    monkeypatch.setattr(batch, "REPO", tmp_path)
    monkeypatch.setattr(batch.subprocess, "run", completed)
    monkeypatch.setattr(sample_match, "restore", unavailable)
    row = batch.run_one("X", tmp_path / "answer.json", 4, [], sample_dir=tmp_path / "local")
    assert len(commands) == 1 and row["total_tokens"] == 23 and "error" not in row
    warnings = capsys.readouterr().err
    assert "summary unavailable" in warnings and PRIVATE not in warnings


def test_batch_reports_missing_log_overlap_separately_from_missing_counts(tmp_path, monkeypatch, capsys):
    def completed(cmd, **kwargs):
        Path(cmd[cmd.index("--out") + 1]).write_text(json.dumps(ANSWER), encoding="utf8")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(batch, "REPO", tmp_path)
    monkeypatch.setattr(batch.subprocess, "run", completed)
    monkeypatch.setattr(sample_match, "restore", lambda *_: {"matrix": {}, "reason": "frontend"})
    row = batch.run_one("X", tmp_path / "answer.json", 4, [], sample_dir=tmp_path / "local")
    assert row["total_tokens"] == 23 and "error" not in row
    warnings = capsys.readouterr().err
    assert "overlap unknown" in warnings and "summary unavailable" not in warnings


@pytest.mark.parametrize("delay", [-1, True, "NaN", "Infinity", "bad", []])
def test_reject_invalid_delay_before_workload_or_model_actions(run, delay):
    run.case["investigate_after_s"] = delay
    with pytest.raises(SystemExit) as failure:
        run.invoke("invalid.json")
    assert failure.value.code == 2 and not run.events and not run.out.exists()
