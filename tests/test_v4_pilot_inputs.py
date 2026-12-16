"""Two in-memory CLI boundaries. All manifests, questions and answers are temporary fixtures."""

import json
import subprocess
import sys
from hashlib import sha256

import pytest
import test_log_assertion_cli as learning
import test_v4_inputs as inputs
from test_holmes_io import simulate

from scripts import holmes_batch as batch
from scripts import holmes_pilot as pilot
from triage import lifecycle, v4_inputs

stub_pilot, experiment, trial = learning.stub_pilot, learning.experiment, learning.trial
FLAG = "--v4-input-sha256"
FIELD = "v4_input_sha256"
ERROR = "unexpected_v4_inputs"
DRAW = ["old_oomkill", "failing_job"]


@pytest.fixture
def run(trial, tmp_path, monkeypatch):
    assert batch.REPO == pilot.REPO == pilot.OUT == tmp_path
    monkeypatch.setattr(subprocess, "Popen", lambda *_a, **_kw: pytest.fail("unexpected subprocess"))
    inputs.write_inputs(tmp_path)
    monkeypatch.setattr(lifecycle, "REPO", tmp_path)
    monkeypatch.setattr(lifecycle, "AMBIENT_MANIFEST", tmp_path / inputs.AMBIENT)
    trial.noises = inputs.catalog()
    monkeypatch.setattr(pilot, "load_noises", lambda: trial.noises)
    (sc,) = trial.scenarios
    sc.update(inject=inputs.case()["inject"], reset=[])
    trial.file = tmp_path / "answer.json"

    def receipt(draw):
        binding = v4_inputs.capture(tmp_path, {"S01": sc}, ["S01"], "random" if draw else "none", trial.noises)
        return v4_inputs.job(binding, "S01", draw)

    trial.receipt = receipt
    return trial


@pytest.mark.parametrize("draw", [[], ["old_oomkill"], DRAW, DRAW[::-1]])
def test_batch_passes_only_the_job_digest_to_pilot_and_none_to_holmes(run, monkeypatch, draw):
    expected = run.receipt(draw)
    ask = pilot.holmes_io.run_cli

    def protected(cmd, env, path):
        for value in (FLAG, expected, "private-catalog", "private-manifest"):
            assert value not in str(cmd) and value not in str(env)
        return ask(cmd, env, path)

    monkeypatch.setattr(pilot.holmes_io, "run_cli", protected)
    row = batch.run_one("S01", run.file, 5, draw, v4_input_sha256=expected)
    (command,) = run.pilots
    assert command.count(FLAG) == 1 and command[command.index(FLAG) + 1] == expected
    assert command[command.index("--noise") + 1] == ",".join(draw)
    assert run.lifecycle == ["verify_healthy", "inject", "confirm", "reset"]
    (ask_command,) = run.asks
    payload = run.file.read_bytes()
    saved = json.loads(payload)
    assert saved["prompt"] == run.original == ask_command[ask_command.index("ask") + 1]
    assert not row.get("error") and row["answer_sha256"] == sha256(payload).hexdigest()
    assert saved[FIELD] == row[FIELD] == expected
    assert v4_inputs.PLAN not in saved and v4_inputs.PLAN not in row
    assert row["total_tokens"] == 17 and row["num_llm_calls"] == 1


def test_omission_preserves_unbound_single_run(run):
    row = batch.run_one("S01", run.file, 5, [])
    (command,) = run.pilots
    assert not row.get("error") and FLAG not in command
    assert FIELD not in row and FIELD not in json.loads(run.file.read_bytes())


@pytest.mark.parametrize(
    "invalid", ["", "A" * 64, "g" * 64, "a" * 63, "a" * 65, "a" * 64 + "\n", False, 1, [], {}]
)
def test_invalid_batch_digest_rejected_before_child_launch(run, invalid):
    row = batch.run_one("S01", run.file, 5, [], v4_input_sha256=invalid)
    assert row["error"] == ERROR and row["exit"] is None
    assert not {FIELD, "answer", "answer_sha256"}.intersection(row)
    assert not run.pilots and not run.asks and not run.lifecycle and not run.file.exists()


@pytest.mark.parametrize(
    "change",
    [
        "empty",
        "wrong",
        "wrong_bank",
        "wrong_app",
        "definition",
        "ambient_path",
        "missing_input",
        inputs.BASE,
        inputs.AMBIENT,
        inputs.injector("S01"),
        inputs.SHARED,
        inputs.NOISE["failing_job"],
        "draw_order",
        "noise_description",
    ],
)
def test_pilot_refuses_mismatch_before_cluster_setup(run, monkeypatch, tmp_path, change):
    expected = run.receipt(DRAW)
    (sc,) = run.scenarios
    draw = DRAW
    if change == "empty":
        expected = ""
    elif change == "wrong":
        expected = "0" * 64
    elif change == "wrong_bank":
        sc["bank"] = 3
    elif change == "wrong_app":
        sc["app"] = "lab"
    elif change == "definition":
        sc["answer"]["cause_category"] = "revised"
    elif change == "ambient_path":
        monkeypatch.setattr(lifecycle, "AMBIENT_MANIFEST", tmp_path / inputs.BASE)
    elif change == "missing_input":
        (tmp_path / inputs.SHARED).unlink()
    elif change == "draw_order":
        draw = DRAW[::-1]
    elif change == "noise_description":
        run.noises[0]["description"] = "revised"
    else:
        (tmp_path / change).write_bytes(b"revision\n")
    monkeypatch.setattr(pilot, "KubectlRunner", lambda **kw: pytest.fail("unexpected cluster setup"))
    args = ["pilot", "S01", "--noise", ",".join(draw), FLAG, expected, "--out", str(run.file)]
    monkeypatch.setattr(sys, "argv", args)
    with pytest.raises(SystemExit) as exc:
        pilot.main()
    assert exc.value.code == 2 and not run.asks and not run.lifecycle and not run.file.exists()


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("value", ["same", "wrong", None])
def test_model_cannot_issue_its_own_receipt_even_if_correct(run, monkeypatch, enabled, value):
    expected = run.receipt([])
    claim = expected if value == "same" else value
    reply = {"result": "synthetic", "total_tokens": 27, "num_llm_calls": 2, FIELD: claim}
    monkeypatch.setattr(pilot.holmes_io, "run_cli", lambda *_: reply)
    row = batch.run_one("S01", run.file, 5, [], v4_input_sha256=expected if enabled else None)
    attempt = json.loads(run.file.read_bytes())
    assert attempt["error"] == ERROR and FIELD not in attempt
    assert row["error"] == "pilot_exit" and row["usage_incomplete"]
    assert not {FIELD, "answer", "answer_sha256"}.intersection(row)
    assert row["total_tokens"] == 27 and row["num_llm_calls"] == 2
    assert run.lifecycle == ["verify_healthy", "inject", "confirm", "reset"]


@pytest.mark.parametrize(
    "enabled,receipt",
    [
        (True, {}),
        (True, {FIELD: None}),
        (True, {FIELD: "0" * 64}),
        (True, {FIELD: [1]}),
        (False, {FIELD: None}),
        (False, {FIELD: "0" * 64}),
    ],
)
def test_batch_rejects_incorrect_pilot_receipts_without_losing_usage(run, monkeypatch, enabled, receipt):
    raw = {"result": "synthetic", "total_tokens": 32, "num_llm_calls": 3, "prompt_version": "v4", **receipt}
    calls = []
    simulate(monkeypatch, json.dumps(raw), 0, calls)
    row = batch.run_one("S01", run.file, 5, [], v4_input_sha256=run.receipt([]) if enabled else None)
    assert row["error"] == ERROR and calls == [1]
    assert not {FIELD, "answer", "answer_sha256"}.intersection(row)
    assert row["total_tokens"] == 32 and row["num_llm_calls"] == 3


@pytest.mark.parametrize("status,reason", [(1, "pilot_exit"), (124, "pilot_timeout")])
def test_receipt_does_not_upgrade_an_interrupted_pilot(run, monkeypatch, status, reason):
    expected = run.receipt([])
    raw = {"result": "synthetic", "total_tokens": 36, "prompt_version": "v4", FIELD: expected}

    def child(cmd, **kwargs):
        run.file.write_text(json.dumps(raw), encoding="utf8")
        if status == 124:
            raise subprocess.TimeoutExpired(cmd, 1)
        return subprocess.CompletedProcess(cmd, status)

    monkeypatch.setattr(subprocess, "run", child)
    row = batch.run_one("S01", run.file, 5, [], v4_input_sha256=expected)
    assert row["error"] == reason and row["usage_incomplete"] and row["total_tokens"] == 36
    assert not {FIELD, "answer", "answer_sha256"}.intersection(row)


def test_manifest_change_during_observation_resets_without_model_call(run, monkeypatch):
    expected = run.receipt([])
    observe = pilot.remediate.observe

    def changed(*args, **kwargs):
        lifecycle.AMBIENT_MANIFEST.write_bytes(b"updated while observing\n")
        return observe(*args, **kwargs)

    monkeypatch.setattr(pilot.remediate, "observe", changed)
    monkeypatch.setattr(sys, "argv", ["pilot", "S01", FLAG, expected, "--out", str(run.file)])
    with pytest.raises(SystemExit) as exc:
        pilot.main()
    assert exc.value.code and not run.asks and not run.file.exists()
    assert run.lifecycle == ["verify_healthy", "inject", "confirm", "reset"]


def test_manifest_change_during_model_call_preserves_usage_and_prevents_success(run, monkeypatch):
    expected = run.receipt([])
    ask = pilot.holmes_io.run_cli

    def changed(cmd, env, path):
        data = ask(cmd, env, path)
        lifecycle.AMBIENT_MANIFEST.write_bytes(b"updated while diagnosing\n")
        return data

    monkeypatch.setattr(pilot.holmes_io, "run_cli", changed)
    row = batch.run_one("S01", run.file, 5, [], v4_input_sha256=expected)
    attempt = json.loads(run.file.read_bytes())
    assert attempt["error"] == ERROR and FIELD not in attempt
    assert row["error"] == "pilot_exit" and row["usage_incomplete"]
    assert not {FIELD, "answer", "answer_sha256"}.intersection(row)
    assert row["total_tokens"] == 17 and row["num_llm_calls"] == 1
    assert len(run.asks) == 1 and run.lifecycle == ["verify_healthy", "inject", "confirm", "reset"]
