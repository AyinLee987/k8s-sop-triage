"""No credentials. One Deployment with a sidecar before the application and a separate init container."""

import json
from copy import deepcopy
from pathlib import Path

import pytest
import yaml
from cpu_sweep_wire import _State

from triage import boutique
from triage.cpu_sweep import Calibration, SweepError, cpu, main_container
from triage.kube import FakeRunner, KubeResult


class Lab:
    def __init__(self):
        self.state = _State()
        self.rolls = 0
        self.mode = ""
        self.runner = FakeRunner(self.handle)

    def handle(self, args):
        assert args[:2] == ["-n", "boutique"]
        if args[2] == "get":
            assert args[3:] == ["deployment/cartservice", "-o", "json"]
            return KubeResult(True, json.dumps(self.state.current()))
        if args[2] == "rollout":
            self.rolls += 1
            if self.mode == "stop" and self.rolls == 1:
                raise KeyboardInterrupt
            if self.mode == "timeout" and self.rolls == 1:
                return KubeResult(False, "", timed_out=True)
            return KubeResult(True, "")
        assert args[2:6] == ["patch", "deployment/cartservice", "--type=json", "-p"]
        assert args[7:] == ["-o", "json"]
        if self.mode == "deny" or (self.mode == "deny_restore" and self.state.patch):
            return KubeResult(False, "", "private-configuration", 1)
        if self.mode == "second" and self.rolls == 1 and len(self.state.patch) == 1 and "25m" in args[6]:
            return KubeResult(False, "", "private-configuration", 1)
        result = self.state.apply(json.loads(args[6]))
        if self.mode == "lost":
            return KubeResult(False, "", timed_out=True)
        if self.mode == "malformed":
            return KubeResult(True, "private")
        return KubeResult(True, json.dumps(result))


def test_scope_is_the_main_container_in_every_pinned_deployment():
    path = Path(__file__).resolve().parents[1] / boutique.BASELINE_FILE
    names = set()
    for obj in yaml.safe_load_all(path.read_text(encoding="utf8")):
        if obj and obj["kind"] == "Deployment":
            name = obj["metadata"]["name"]
            names.add(name)
            (container,) = obj["spec"]["template"]["spec"]["containers"]
            assert container["name"] == main_container(name)
    assert names == set(boutique.BOUTIQUE_DEPLOYMENTS)
    for name in boutique.AMBIENT_DEPLOYMENTS:
        with pytest.raises(SweepError):
            main_container(name)


def test_live_baseline_once_across_limits_and_revision_changes():
    lab = Lab()
    before = deepcopy(lab.state.obj["spec"])
    with Calibration(lab.runner, "cartservice") as c:
        assert c.original.values == ("300m", "50m")
        for lim in ("40m", "40m", "25m"):
            c.apply(lim)
            assert c.verify().values == (lim, lim)
    assert lab.rolls == 4 and len(lab.state.patch) == 3
    assert lab.state.obj["spec"] == before
    for patch in lab.state.patch:
        assert [e["op"] for e in patch] == ["test"] * 6 + ["replace"] * 2
        assert patch[3]["value"] == "server"


@pytest.mark.parametrize("mode", ["timeout", "stop", "second"])
def test_failure_after_confirmed_change_restores_the_original_once(mode):
    lab = Lab()
    lab.mode = mode
    before = deepcopy(lab.state.obj["spec"])
    with (
        pytest.raises(KeyboardInterrupt if mode == "stop" else SweepError),
        Calibration(lab.runner, "cartservice") as c,
    ):
        c.apply("40m")
        c.apply("25m")
    assert lab.state.obj["spec"] == before and len(lab.state.patch) == 2


@pytest.mark.parametrize("mode", ["deny", "lost", "malformed", "deny_restore"])
def test_no_guess_after_unacknowledged_change(mode):
    lab = Lab()
    lab.mode = mode
    with (
        pytest.raises(SweepError, match="restore unconfirmed") as e,
        Calibration(lab.runner, "cartservice") as c,
    ):
        c.apply("40m")
    assert "private" not in str(e.value) and "300m" in str(e.value) and "50m" in str(e.value)
    assert lab.rolls == int(mode == "deny_restore")
    assert len(lab.state.patch) == int(mode != "deny")


@pytest.mark.parametrize("mode", ["uid", "cpu", "spec", "order"])
def test_refuse_to_overwrite_a_concurrent_change(mode):
    lab = Lab()
    with (
        pytest.raises(SweepError, match="restore unconfirmed"),
        Calibration(lab.runner, "cartservice") as c,
    ):
        c.apply("25m")
        obj = lab.state.obj
        cs = obj["spec"]["template"]["spec"]["containers"]
        if mode == "uid":
            obj["metadata"]["uid"] = "other"
        elif mode == "cpu":
            cs[1]["resources"]["limits"]["cpu"] = "55m"
        elif mode == "spec":
            cs[0]["image"] = "other:v2"
        else:
            cs.reverse()
        changed = deepcopy(obj)
    assert lab.state.obj == changed and len(lab.state.patch) == 1


@pytest.mark.parametrize("bad", ["0m", "1Gi", "-1", ".0001", "nan", "3m,foo=1", None, 1, False, ""])
def test_limits_fail_before_writes(bad):
    lab = Lab()
    with pytest.raises(SweepError), Calibration(lab.runner, "cartservice") as c:
        c.apply(bad)
    assert not lab.state.patch and not lab.rolls


def test_normalization_and_context():
    assert [cpu(v) for v in (".025", "0.5", "1000m", "1.250")] == ["25m", "500m", "1", "1250m"]
    lab = Lab()
    c = Calibration(lab.runner, "cartservice")
    with pytest.raises(SweepError):
        c.apply("25m")
    with c:
        pass
    with pytest.raises(SweepError):
        c.apply("25m")
    assert not lab.state.patch


class Concurrent(Lab):
    """Change the live object after the tool reads the version to restore."""

    def __init__(self, mode):
        super().__init__()
        self.mode = mode
        self.attempts = []

    def handle(self, args):
        if args[2] != "patch" or not self.state.patch:
            return super().handle(args)
        ops = json.loads(args[6])
        self.attempts.append(ops)
        if len(self.attempts) > 1 and self.mode != "twice":
            return super().handle(args)
        if self.mode in ("committed", "decode"):
            self.state.apply(ops)
            if self.mode == "decode":
                raise UnicodeError("private")
        else:
            obj = self.state.obj
            obj["metadata"]["resourceVersion"] = str(int(obj["metadata"]["resourceVersion"]) + 1)
            if self.mode == "spec":
                obj["spec"]["replicas"] += 1
            if self.mode == "uid":
                obj["metadata"]["uid"] = "other"
        return KubeResult(False, "", "private")


@pytest.mark.parametrize("mode", ["bump", "committed", "decode"])
def test_recover_only_a_confirmed_restore_or_newer_version_with_identical_config(mode):
    lab = Concurrent(mode)
    original = deepcopy(lab.state.obj["spec"])
    with Calibration(lab.runner, "cartservice") as trial:
        trial.apply("25m")
    assert lab.state.obj["spec"] == original and len(lab.state.patch) == 2
    assert lab.rolls == 2 and len(lab.attempts) == (2 if mode == "bump" else 1)
    if mode == "bump":
        assert [ops[1]["value"] for ops in lab.attempts] == ["103", "104"]


@pytest.mark.parametrize("mode", ["twice", "spec", "uid"])
def test_never_loop_or_overwrite_unrelated_changes(mode):
    lab = Concurrent(mode)
    with (
        pytest.raises(SweepError, match="restore unconfirmed") as exc,
        Calibration(lab.runner, "cartservice") as trial,
    ):
        trial.apply("25m")
    assert "private" not in str(exc.value) and lab.rolls == 1 and len(lab.state.patch) == 1
    assert len(lab.attempts) == (2 if mode == "twice" else 1)


def test_an_already_restored_original_is_checked_but_not_written_again():
    lab = Lab()
    original = deepcopy(lab.state.obj["spec"])
    with Calibration(lab.runner, "cartservice") as trial:
        trial.apply("25m")
        lab.state.obj["spec"] = original
        lab.state._bump()
    assert lab.rolls == 2 and len(lab.state.patch) == 1 and trial.current.values == ("300m", "50m")
