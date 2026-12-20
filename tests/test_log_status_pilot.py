"""Isolate the log status pilot. All lifecycle, CLI and preflight operations use local fakes."""

import subprocess
import sys

import pytest
import test_coach_pilot_v2 as base
from test_coach_experiment import _empty_kind

from scripts import holmes_pilot as pilot
from triage import log_status_run as status

stub_pilot, experiment, trial, invoke = base.stub_pilot, base.experiment, base.trial, base.invoke
FLAG = "--log-source-status"


def reply():
    return {**base._child(_empty_kind()), status.SUMMARY: {"turns": 0, "notes": 0, "bytes": 0}}


@pytest.fixture
def probe(invoke, trial, monkeypatch):
    def run(command, **kwargs):
        assert not trial.lifecycle and not trial.asks
        assert command == [
            sys.executable,
            "-I",
            "-B",
            str(pilot.REPO / "scripts" / "holmes_log_status.py"),
            "--preflight",
        ]
        assert not {"OPENAI_API_KEY", "KUBECONFIG", "CUSTOM_SKILL_PATHS"}.intersection(kwargs["env"])
        assert kwargs["check"] and kwargs["timeout"] == 90
        assert kwargs["stdin"] == kwargs["stderr"] == kwargs["stdout"] == subprocess.DEVNULL
        trial.preflight.append(command)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", run)
    return invoke


@pytest.mark.parametrize("active", [False, True])
def test_pilot_scope_and_arguments_are_preserved(probe, trial, active):
    data = reply()
    if not active:
        del data[status.SUMMARY]
    code, stored = probe(*([FLAG] if active else []), reply=data)
    assert code == 0
    (cmd,) = trial.asks
    assert FLAG not in cmd and "--preflight" not in cmd
    assert cmd[cmd.index("ask") + 1] == trial.original == stored["prompt"]
    assert stored["total_tokens"] == data["total_tokens"]
    if active:
        (preflight,) = trial.preflight
        assert preflight[:-1] == cmd[: cmd.index("ask")]
        assert stored[status.MODE] == status.VALUE and status.valid(stored)
    else:
        assert cmd[0] == "holmes" and not trial.preflight and not status.FIELDS.intersection(stored)


@pytest.mark.parametrize("bad", ["missing", "mode", "forged", "unknown", "wrong-arm"])
def test_bad_attempt_cannot_look_like_ordinary_success(probe, trial, bad):
    answer = reply()
    if bad == "missing":
        del answer[status.SUMMARY]
    if bad == "mode":
        answer[status.MODE] = status.VALUE
    if bad == "forged":
        answer[status.SUMMARY].update(turns=1, notes=1, bytes=200)
    if bad == "unknown":
        answer[status.SUMMARY]["extra"] = 0
    code, stored = probe(*([] if bad == "wrong-arm" else [FLAG]), reply=answer)
    assert code == 1 and stored["error"] == "unexpected_log_source_status"
    assert stored["total_tokens"] == answer["total_tokens"]
    assert trial.lifecycle[-1] == "reset"


@pytest.mark.parametrize("bad", ["legacy", "binary", "missing", "timeout", "exit"])
def test_incompatible_child_never_reaches_injection(probe, trial, monkeypatch, bad):
    def fail(cmd, **kwargs):
        if bad == "exit":
            raise subprocess.CalledProcessError(1, cmd)
        if bad == "timeout":
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
        if bad == "missing":
            raise OSError()
        pytest.fail("unexpected probe")

    if bad == "binary":
        monkeypatch.setattr(pilot, "HOLMES", "custom")
    if bad == "legacy":
        pilot.os.environ["USE_LEGACY_KUBERNETES_LOGS"] = "true"
    monkeypatch.setattr(subprocess, "run", fail)
    with pytest.raises(SystemExit, match=FLAG):
        probe(FLAG)
    assert not trial.lifecycle and not trial.asks


@pytest.mark.parametrize("bad", [{"app": "other"}, {"bank": 3}, {"pool": "test"}, {"split": "holdout"}])
def test_only_learning_cases_even_with_allow_test(probe, trial, bad):
    trial.scenarios[0].update(bad)
    with pytest.raises(SystemExit, match="learn"):
        probe(FLAG, "--allow-test")
    assert not trial.lifecycle and not trial.preflight


@pytest.mark.parametrize(
    "option",
    [
        "--log-window-ms",
        "--log-feedback",
        "--coach-feedback",
        "--coach-feedback-v2",
        "--cart-feedback",
        "--endpoint-feedback",
    ],
)
def test_refuse_other_adapters(probe, trial, option):
    with pytest.raises(SystemExit) as exc:
        probe(FLAG, option)
    assert exc.value.code == 2 and not trial.lifecycle and not trial.preflight
