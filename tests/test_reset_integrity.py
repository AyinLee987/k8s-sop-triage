"""A healthy application cannot erase failed cleanup, even after the paid answer was saved."""

import json
import sys
from types import SimpleNamespace

import pytest
import test_pilot_sample

from scripts import holmes_batch as batch
from scripts import holmes_pilot as pilot
from triage.boutique import AMBIENT_DEPLOYMENTS, BOUTIQUE_DEPLOYMENTS
from triage.kube import FakeRunner, KubeResult
from triage.lifecycle import BoutiqueLifecycle, EnvironmentError_, Lifecycle, StepLog

run = test_pilot_sample.run
SCENARIO = {"reset": [{"kubectl": ["reset-a"]}, {"kubectl": ["reset-b"]}]}
NOISE = [{"id": "probe", "remove": [{"kubectl": ["remove-noise"]}]}]


def _make(app, handler):
    fake = FakeRunner(handler)
    if app == "lab":
        lc = Lifecycle(fake, "lab", "/synthetic")
    else:
        lc = BoutiqueLifecycle(fake, "/synthetic")
    lc.health_problems = list
    return lc


def _reset(app, fail_at=None):
    def handler(args):
        if len(lc.k.calls) == fail_at:
            return KubeResult(False, "", "sensitive synthetic message", 1)
        return KubeResult(True, "OK")

    lc = _make(app, handler)
    log = StepLog()
    scenario = {**SCENARIO, "bank": 4 if app == "v4" else 3}
    args = scenario, log, NOISE if app == "lab" else []
    if fail_at is None:
        lc.reset(*args)
        assert all(entry["ok"] for entry in log.entries)
    else:
        with pytest.raises(EnvironmentError_, match="reset incomplete") as raised:
            lc.reset(*args)
        assert "sensitive synthetic message" not in str(raised.value)
        resets = [e for e in log.entries if e["phase"] == "reset"]
        assert not resets[-1]["ok"]
    assert any(e["phase"] == "verify_recovered" and e["ok"] for e in log.entries)
    return lc.k.calls


@pytest.mark.parametrize("app", ["lab", "boutique", "v4"])
def test_all_repairs_and_recovery_checks_continue_after_a_failed_step(app):
    calls = _reset(app)
    expected = [["reset-a"], ["reset-b"]]
    if app == "lab":
        expected.insert(0, ["remove-noise"])
        assert calls[3][2:4] == ["rollout", "restart"]
        assert len(calls) == 7
    else:
        deps = BOUTIQUE_DEPLOYMENTS + (AMBIENT_DEPLOYMENTS if app == "v4" else ())
        assert [c[4] for c in calls[2:-1]] == [f"deployment/{name}" for name in deps]
        assert "--raw" in calls[-1]
    assert calls[: len(expected)] == expected
    for ordinal in range(1, len(calls) + int(app == "lab")):
        assert _reset(app, ordinal) == calls


def test_many_errors_are_retained_even_when_recovery_is_unhealthy():
    def handle(args):
        return KubeResult(False, "", "synthetic", 1)

    lc = _make("lab", handle)
    lc.health_problems = lambda: ["still broken"]
    lc.verify_healthy = lambda log, phase: Lifecycle.verify_healthy(lc, log, phase, wait_s=0)
    log = StepLog()
    with pytest.raises(EnvironmentError_, match="still broken"):
        lc.reset(SCENARIO, log, NOISE)
    summary, health = log.entries[-2:]
    assert summary["phase"] == "reset" and summary["detail"].count("failed") == 7
    assert health["phase"] == "verify_recovered" and not health["ok"]


@pytest.mark.parametrize("app", ["boutique", "lab"])
def test_paid_pilot_with_failed_repair_is_charged_once_and_cannot_be_graded(run, monkeypatch, tmp_path, app):
    def handle(args):
        if args == ["reset-a"]:
            return KubeResult(False, "", "synthetic", 1)
        return KubeResult(True, "OK")

    lc = _make(app, handle)
    if app == "lab":
        run.case.pop("app")
    run.case.update(SCENARIO)
    lc.inject = lambda *_: None
    lc.confirm = lambda *_: None
    lc.confirm_since = "confirmed"
    monkeypatch.setattr(pilot, "make_lifecycle", lambda *_: lc)
    monkeypatch.setattr(pilot.remediate, "observe", lambda *_a, **_kw: run.observation)

    def subprocess_run(cmd, **kwargs):
        with monkeypatch.context() as child:
            child.setattr(sys, "argv", cmd[1:])
            with pytest.raises(EnvironmentError_, match="reset incomplete"):
                pilot.main()
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr(batch, "REPO", tmp_path)
    monkeypatch.setattr(batch, "load_scenarios", lambda **_: [run.case])
    monkeypatch.setattr(batch, "subprocess", SimpleNamespace(run=subprocess_run, DEVNULL=-1))
    monkeypatch.setattr(batch, "grade", lambda *_: pytest.fail("paid failure was graded"))
    monkeypatch.setenv("ADMIN_CONTEXT", "synthetic")
    monkeypatch.setenv("LLM_MODEL", "synthetic")
    monkeypatch.setattr(sys, "argv", ["batch", "--tag", "reset", "--scenarios", "synthetic", "--repeats", "2"])
    assert batch.main() == 1
    root = tmp_path / "results/holmes_batch/reset"
    row = json.loads((root / "runs.jsonl").read_bytes())
    assert row["error"] == "pilot_exit" and row["grade"] is None
    assert row["total_tokens"] == 23 and row["usage_incomplete"]
    assert len(run.commands) == 1
    assert not (root / "synthetic-r1.json").exists()
    assert not list((root / ".batch").glob("ready-*.json"))
    assert ["reset-b"] in lc.k.calls
    (attempt,) = (root / ".batch/attempts").glob("*/synthetic-r1.json")
    assert json.loads(attempt.read_bytes())["total_tokens"] == 23
    (receipt,) = (root / ".batch/starts").glob("*.json")
    saved = json.loads(receipt.read_bytes())
    assert saved["state"] == "failed" and saved["total_tokens"] == 23
    with pytest.raises(SystemExit, match="previous attempt"):
        batch.main()
    assert len(run.commands) == 1
