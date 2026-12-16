"""Isolated single-run pilot checks. No cluster, subprocess, model or batch invocation."""

import json
import subprocess
import sys
from copy import deepcopy

import pytest
import test_log_assertion_cli as learning
from test_coach_experiment import COUNT, KEY, MODE, _empty_kind
from test_coach_experiment_v2 import V2, tagged_v2
from test_query_arguments_history import _history
from test_trajectory_cost import SECRET

from scripts import holmes_pilot as pilot
from triage import coach_experiment, log_feedback, log_precision

stub_pilot, experiment, trial = learning.stub_pilot, learning.experiment, learning.trial
FLAG, INNER = "--coach-feedback-v2", "--with-coach-feedback-v2"
OTHERS = ("--log-feedback", "--cart-feedback", "--endpoint-feedback")


def _child(raw):
    return {k: v for k, v in raw.items() if k not in (KEY, "prompt_version")}


@pytest.fixture
def invoke(trial, tmp_path, monkeypatch):
    assert pilot.REPO == pilot.OUT == tmp_path
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("unexpected child process"))
    path = tmp_path / "answer.json"

    def run(*options, reply=None):
        def ask(cmd, env, out):
            assert out == path and reply is not None
            trial.asks.append(cmd)
            data = deepcopy(reply)
            if "messages" in data:
                data["messages"][1]["content"] = cmd[cmd.index("ask") + 1]
            return data

        monkeypatch.setattr(pilot.holmes_io, "run_cli", ask)
        monkeypatch.setattr(sys, "argv", ["pilot", "S01", *options, "--out", str(path)])
        status = pilot.main()
        assert trial.lifecycle == ["verify_healthy", "inject", "confirm", "reset"]
        assert len(trial.asks) == 1
        return status, json.loads(path.read_bytes())

    return run


@pytest.mark.parametrize("options", [[], ["--log-window-ms", "--prompt", "v4"]])
@pytest.mark.parametrize("eligible", [False, True])
def test_explicit_v2_keeps_the_prompt_and_verifies_zero_or_both_query_hints(invoke, trial, options, eligible):
    raw = tagged_v2(["table", "jq"]) if eligible else _empty_kind()
    status, saved = invoke(FLAG, *options, reply=_child(raw))
    (cmd,) = trial.asks
    assert trial.preflight == [flag for flag in options if flag == "--log-window-ms"] + ["--log-feedback"]
    expected = [sys.executable, "-I", str(pilot.REPO / "scripts" / "holmes_log_feedback.py")]
    if "--log-window-ms" in options:
        expected.append("--with-window-ms")
        assert saved["log_window_mode"] == log_precision.MODE
    assert cmd[: cmd.index("ask")] == [*expected, INNER] and cmd.count(INNER) == 1
    assert FLAG not in cmd and "--with-coach-feedback" not in cmd
    assert cmd[cmd.index("ask") + 1] == trial.original == saved["prompt"]
    assert status == 0 and saved[KEY] == V2 and COUNT not in saved
    assert saved["prompt_version"] == "v4" and saved["total_tokens"] == raw["total_tokens"]
    assert coach_experiment.check(saved, V2) == (None, 2 if eligible else 0)
    assert not any(f"{name}_feedback_mode" in saved for name in ("endpoint", "cart", "log"))


@pytest.mark.parametrize("other", ["--coach-feedback", *OTHERS])
def test_v2_is_mutually_exclusive_before_setup(invoke, trial, other):
    with pytest.raises(SystemExit) as exc:
        invoke(other, FLAG)
    assert exc.value.code == 2 and not trial.lifecycle and not trial.preflight


def test_abbreviated_version_cannot_enable_v2(invoke, trial):
    with pytest.raises(SystemExit) as exc:
        invoke("--coach-feedback-v")
    assert exc.value.code == 2 and not trial.lifecycle and not trial.preflight


@pytest.mark.parametrize("tagged", [False, True])
def test_v1_accepts_the_same_query_error_only_without_the_v2_header(invoke, trial, tagged):
    reply = _child(tagged_v2() if tagged else _history(["jq"]))
    status, saved = invoke("--coach-feedback", reply=reply)
    (command,) = trial.asks
    assert "--with-coach-feedback" in command and INNER not in command and saved[KEY] == MODE
    if tagged:
        assert status == 1 and saved["error"] == "invalid_coach_feedback"
    else:
        assert status == 0 and coach_experiment.check(saved, MODE) == (None, 0)


@pytest.mark.parametrize(
    "patch,prompt",
    [
        ({"app": "other"}, "v4"),
        ({"bank": 3}, "v4"),
        ({"pool": "test"}, "auto"),
        ({"split": "holdout"}, "v4"),
        ({}, "v3"),
    ],
)
def test_allow_test_cannot_override_learning_scope(invoke, trial, monkeypatch, patch, prompt):
    trial.scenarios[0].update(patch)
    monkeypatch.setattr(pilot, "KubectlRunner", lambda **kw: pytest.fail("unexpected setup"))
    with pytest.raises(SystemExit, match="learn"):
        invoke(FLAG, "--prompt", prompt, "--allow-test")
    assert not trial.lifecycle and not trial.asks


@pytest.mark.parametrize("problem", ["binary", "logs", "package"])
def test_v2_keeps_the_pinned_python_log_preflight_before_injection(invoke, trial, monkeypatch, problem):
    if problem == "binary":
        monkeypatch.setattr(pilot, "HOLMES", "other")
    elif problem == "logs":
        pilot.os.environ["USE_LEGACY_KUBERNETES_LOGS"] = "true"
    else:

        def reject():
            raise ValueError("synthetic package mismatch")

        monkeypatch.setattr(log_feedback, "installed_root", reject)
    with pytest.raises(SystemExit, match="standard CLI|pinned"):
        invoke(FLAG)
    assert not trial.lifecycle and not trial.asks


@pytest.mark.parametrize("damage", ["omitted", "own_mode", "old_mode", "own_count", "body"])
def test_v2_invalid_success_keeps_the_paid_attempt_without_printing_it(invoke, capsys, damage):
    reply = _child(tagged_v2())
    if damage == "omitted":
        reply = _child(_history(["jq"]))
    elif damage == "body":
        reply["tool_calls"][0]["result"]["data"] += " "
    else:
        reply.update({"own_mode": {KEY: V2}, "old_mode": {KEY: MODE}, "own_count": {COUNT: 1}}[damage])
    status, saved = invoke(FLAG, reply=reply)
    assert status == 1 and saved[KEY] == V2 and saved["total_tokens"] == reply["total_tokens"]
    assert saved["error"] in ("invalid_coach_feedback", "unexpected_coach_feedback_mode")
    captured = capsys.readouterr()
    assert reply["result"] not in captured.out and SECRET not in str(captured)


def test_timeout_retains_mode_and_usage_without_implying_zero_hints(invoke):
    failure = {"error": "holmes_timeout", "exit": None, "total_tokens": 23, "usage_incomplete": True}
    status, saved = invoke(FLAG, reply=failure)
    assert status == 124 and saved[KEY] == V2 and COUNT not in saved
    assert failure.items() <= saved.items()


@pytest.mark.parametrize("option", [None, *OTHERS])
@pytest.mark.parametrize("leak", [None, "mode", "header", "count"])
def test_noncoach_pilots_reject_unsolicited_coach_headers_or_assignment(invoke, trial, option, leak):
    reply = _child(tagged_v2() if leak == "header" else _history(["jq"]))
    if leak == "mode":
        reply[KEY] = V2
    elif leak == "count":
        reply[COUNT] = 0
    status, saved = invoke(*([option] if option else []), reply=reply)
    assert INNER not in trial.asks[0] and saved["total_tokens"] == reply["total_tokens"]
    if leak:
        assert status == 1 and saved["error"] == "unexpected_coach_feedback_mode"
    else:
        assert status == 0 and KEY not in saved and COUNT not in saved
