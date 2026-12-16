"""Boutique noise ownership and recovery against an in-memory kubectl substitute."""

from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest

from triage.kube import FakeRunner, KubeResult
from triage.lifecycle import BoutiqueLifecycle, EnvironmentError_, StepLog, load_noises

CONFIG = "configmap/ops-scripts"
JOB = "job/stats-report"
SHIPPER = "deployment/log-shipper"
OBJECTS = {"ops-scripts.yaml": CONFIG, "stats-report-job.yaml": JOB, "log-shipper.yaml": SHIPPER}
IDS = ["failing_job", "old_oomkill"]
SCENARIO = {
    "inject": [{"kubectl": ["-n", "{ns}", "set", "env", "deployment/example", "SYNTHETIC=on"]}],
    "reset": [{"kubectl": ["-n", "{ns}", "set", "env", "deployment/example", "SYNTHETIC-"]}],
}


@pytest.fixture
def lab(monkeypatch):
    state = SimpleNamespace(log=StepLog(), live={}, events=[], fail=None)

    def handle(args):
        assert args[:2] == ["-n", "boutique"]
        verb, target, *tail = args[2:]
        if verb == "get" and target == "replicasets":
            state.events.append(("read", target))
            return KubeResult(True, '{"items":[]}')
        if verb == "delete" and target == "events":
            state.events.append(("clear", target))
            return KubeResult(True, "")
        if verb == "set":
            assert target == "env" and tail[0] == "deployment/example"
            state.events.append(("scenario", tail[-1]))
            return KubeResult(True, "")
        if verb == "rollout":
            assert target == "status"
            state.events.append(("rollout", tail[0]))
            return KubeResult(True, "")
        if verb == "wait":
            state.events.append(("wait", tuple(args[3:])))
            if state.fail == "wait":
                return KubeResult(False, "", "synthetic wait failure", 1)
            return KubeResult(True, "")
        if verb in ("get", "create"):
            assert "--allow-missing-template-keys=false" in tail
            assert "-o" in tail and tail[tail.index("-o") + 1] == "jsonpath={.metadata.uid}"
        if verb == "create":
            assert target == "-f"
            target = OBJECTS[Path(tail[0]).name]
        assert target in OBJECTS.values() and verb in ("get", "create", "delete")
        state.events.append((verb, target))
        if state.fail == (verb, target):
            return KubeResult(False, "", "synthetic command failure", 1)
        if verb == "get":
            assert "--ignore-not-found" in tail
            return KubeResult(True, state.live.get(target, ""))
        if verb == "create":
            assert target not in state.live
            uid = str(UUID(int=len(state.events)))
            state.live[target] = uid
            if state.fail == ("timeout", target):
                return KubeResult(False, "", "synthetic timeout", -1, timed_out=True)
            if state.fail == ("no_uid", target):
                return KubeResult(True, "")
            return KubeResult(True, uid)
        if state.fail != ("still_present", target):
            del state.live[target]
        return KubeResult(True, "")

    def healthy(log, phase="verify_healthy", **kwargs):
        state.events.append(("health", phase))
        log.add(phase, True)

    state.lc = BoutiqueLifecycle(FakeRunner(handle), "/synthetic")
    monkeypatch.setattr(state.lc, "clean_slate", lambda *_: state.events.append(("clean", None)))
    monkeypatch.setattr(state.lc, "verify_healthy", healthy)
    return state


def _targets(events, verb):
    return [target for command, target in events if command == verb]


def _recovered(events):
    reset = events.index(("scenario", "SYNTHETIC-"))
    assert _targets(events[:reset], "delete") == _targets(events, "delete")
    assert _targets(events[reset:], "rollout")
    assert events[-1] == ("health", "verify_recovered")


@pytest.mark.parametrize("ids", [IDS, IDS[::-1], IDS[:1], IDS[1:], []])
def test_boutique_creates_only_requested_noise_and_removes_shared_config_last(lab, ids):
    noises = load_noises(ids) if ids else None
    lab.lc.inject(SCENARIO, lab.log, noises)
    objects = [CONFIG, *({"failing_job": JOB, "old_oomkill": SHIPPER}[k] for k in ids)] if ids else []
    events = lab.events
    assert sorted(_targets(events[: events.index(("clean", None))], "get")) == sorted(objects)
    assert _targets(events, "create") == objects
    assert _targets(events, "wait") == [
        tuple(step["kubectl"][3:])
        for noise in noises or []
        for step in noise["apply"]
        if step["kubectl"][2] == "wait"
    ]
    assert events[-1] == ("scenario", "SYNTHETIC=on")
    events.clear()
    lab.lc.reset(SCENARIO, lab.log, noises)
    _recovered(events)
    assert sorted(_targets(events, "delete")) == sorted(objects) and not lab.live
    for target in objects:
        assert events.index(("get", target)) < events.index(("delete", target))
    if objects:
        assert _targets(events, "delete")[-1] == CONFIG


@pytest.mark.parametrize("target", [CONFIG, JOB, SHIPPER])
@pytest.mark.parametrize("conflict", [True, False])
def test_conflict_or_failed_preflight_read_leaves_even_the_pilot_reset_read_only(lab, target, conflict):
    noises = load_noises(IDS)
    if conflict:
        lab.live[target] = str(UUID(int=77))
    else:
        lab.fail = ("get", target)
    original = lab.live.copy()
    with pytest.raises(EnvironmentError_):
        lab.lc.inject(SCENARIO, lab.log, noises)
    lab.lc.reset(SCENARIO, lab.log, noises)
    assert lab.live == original
    assert ("get", target) in lab.events
    assert all(verb in ("get", "health", "rollout", "read") for verb, _ in lab.events)


@pytest.mark.parametrize("failure", ["wait", ("create", SHIPPER)])
def test_partial_injection_rolls_back_only_objects_already_created(lab, failure):
    noises = load_noises(IDS)
    lab.fail = failure
    with pytest.raises(EnvironmentError_):
        lab.lc.inject(SCENARIO, lab.log, noises)
    assert set(lab.live) == {CONFIG, JOB} and not _targets(lab.events, "scenario")
    lab.events.clear()
    lab.lc.reset(SCENARIO, lab.log, noises)
    assert _targets(lab.events, "delete") == [JOB, CONFIG] and not lab.live
    _recovered(lab.events)


@pytest.mark.parametrize("failure", ["timeout", "no_uid"])
def test_unconfirmed_create_never_authorizes_deletion_or_removal_of_shared_config(lab, failure):
    noises = load_noises(IDS)
    lab.fail = (failure, SHIPPER)
    with pytest.raises(EnvironmentError_):
        lab.lc.inject(SCENARIO, lab.log, noises)
    assert set(lab.live) == {CONFIG, JOB, SHIPPER}
    preserved = {target: lab.live[target] for target in (CONFIG, SHIPPER)}
    lab.events.clear()
    with pytest.raises(EnvironmentError_):
        lab.lc.reset(SCENARIO, lab.log, noises)
    assert lab.live == preserved
    assert _targets(lab.events, "delete") == [JOB]
    _recovered(lab.events)


@pytest.mark.parametrize("target", [CONFIG, JOB, SHIPPER])
@pytest.mark.parametrize("fault", ["replaced", "delete", "get", "still_present"])
def test_cleanup_failure_is_explicit_even_after_the_application_recovers(lab, target, fault):
    noises = load_noises(IDS)
    lab.lc.inject(SCENARIO, lab.log, noises)
    if fault == "replaced":
        lab.live[target] = str(UUID(int=77))
    else:
        lab.fail = (fault, target)
    preserved = {name: lab.live[name] for name in {target, CONFIG}}
    lab.events.clear()
    with pytest.raises(EnvironmentError_):
        lab.lc.reset(SCENARIO, lab.log, noises)
    assert lab.live == preserved
    assert (target in _targets(lab.events, "delete")) == (fault in ("delete", "still_present"))
    assert any(not entry["ok"] for entry in lab.log.entries)
    _recovered(lab.events)


@pytest.mark.parametrize("defect", ["unknown", "duplicate", "lab", "setup", "wait", "invalid"])
def test_bad_plan_fails_before_any_namespace_operation(lab, defect):
    noises = load_noises(IDS)
    if defect == "unknown":
        noises[0]["id"] = "other"
    if defect == "duplicate":
        noises += noises[:1]
    if defect == "lab":
        noises += load_noises(["unrelated_rollout"])
    if defect == "setup":
        noises[1]["apply"][1]["kubectl"][-1] = "other.yaml"
    if defect == "wait":
        noises[1]["apply"][2]["kubectl"][2] = "apply"
    if defect == "invalid":
        noises[1]["apply"] = None
    with pytest.raises(EnvironmentError_):
        lab.lc.inject(SCENARIO, lab.log, noises)
    lab.lc.reset(SCENARIO, lab.log, noises)
    assert not lab.events


@pytest.mark.parametrize("change", ["wrong-name", "other-namespace", "missing", "multi-doc"])
def test_only_expected_local_noise_objects_can_be_created(lab, tmp_path, monkeypatch, change):
    from triage import lifecycle

    noises = load_noises(["failing_job"])
    monkeypatch.setattr(lifecycle, "REPO", tmp_path)
    path = tmp_path / "scenarios" / "noise"
    path.mkdir(parents=True)
    (path / "ops-scripts.yaml").write_text("kind: ConfigMap\nmetadata: {name: ops-scripts}\n")
    text = "kind: Job\nmetadata: {name: stats-report}\n"
    if change == "wrong-name":
        text = text.replace("stats-report", "other")
    elif change == "other-namespace":
        text = text.replace("}", ", namespace: test}")
    elif change == "multi-doc":
        text += "---\n" + text
    if change != "missing":
        (path / "stats-report-job.yaml").write_text(text)
    with pytest.raises(EnvironmentError_):
        lab.lc.inject(SCENARIO, lab.log, noises)
    lab.lc.reset(SCENARIO, lab.log, noises)
    assert not lab.events


def test_repeated_injection_waits_for_cleanup_and_forgets_removed_objects(lab):
    noises = load_noises(IDS)
    lab.lc.inject(SCENARIO, lab.log, noises)
    lab.events.clear()
    with pytest.raises(EnvironmentError_):
        lab.lc.inject(SCENARIO, lab.log, [])
    assert not lab.events
    lab.fail = ("delete", JOB)
    with pytest.raises(EnvironmentError_):
        lab.lc.reset(SCENARIO, lab.log, noises)
    assert set(lab.live) == {CONFIG, JOB}
    lab.live[SHIPPER] = "new-owner"
    lab.fail = None
    lab.events.clear()
    lab.lc.reset(SCENARIO, lab.log, noises)
    assert lab.live == {SHIPPER: "new-owner"}
    assert _targets(lab.events, "delete") == [JOB, CONFIG]
