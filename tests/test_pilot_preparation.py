"""Preparation failures in the real lifecycle stop the pilot before any model call."""

import json

import pytest
import test_pilot_sample

from scripts import holmes_pilot as pilot
from triage.boutique import AMBIENT_DEPLOYMENTS, BOUTIQUE_DEPLOYMENTS
from triage.kube import FakeRunner, KubeResult
from triage.lifecycle import BoutiqueLifecycle, EnvironmentError_, Lifecycle

run = test_pilot_sample.run


@pytest.mark.parametrize(
    "app,failed",
    [
        ("boutique", "apply"),
        ("boutique", "patch"),
        ("boutique", "rollout"),
        ("boutique", "events"),
        ("boutique", "replicasets"),
        ("lab", "events"),
        ("lab", "replicasets"),
    ],
)
def test_preparation_failure_does_not_run_unrelated_reset_or_start_the_agent(run, monkeypatch, app, failed):
    def handle(args):
        if failed in args:
            return KubeResult(False, "", "synthetic error", 1)
        if args[2:4] == ["get", "deployments"]:
            names = BOUTIQUE_DEPLOYMENTS + AMBIENT_DEPLOYMENTS
            inventory = [{"metadata": {"name": name}, "spec": {}} for name in names]
            return KubeResult(True, json.dumps({"items": inventory}))
        return KubeResult(True, '{"items":[]}')

    k = FakeRunner(handle)
    run.case.update(inject=[{"kubectl": ["unexpected-inject"]}], reset=[{"kubectl": ["unexpected-reset"]}])
    if app == "boutique":
        run.case["bank"] = 4
        lc = BoutiqueLifecycle(k, "/synthetic")
    else:
        run.case.pop("app")
        lc = Lifecycle(k, "lab", "/synthetic")
    health = []
    lc.health_problems = lambda: health.append("checked") or []
    monkeypatch.setattr(pilot, "make_lifecycle", lambda *_: lc)
    with pytest.raises(EnvironmentError_):
        run.invoke("unused.json", enabled=False)
    assert any(failed in command for command in k.calls)
    assert not any(command[0].startswith("unexpected-") for command in k.calls)
    assert not any("restart" in command for command in k.calls)
    assert len(health) >= 2
    assert not run.commands and not run.observations and not run.out.exists()
