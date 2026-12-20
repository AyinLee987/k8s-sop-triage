"""Exercise the CLI logic with no subprocess, .env, network or actual sleeps."""

import json
from copy import deepcopy

import pytest
from test_cpu_sample import Cluster

from scripts import sweep_cpu_limit as tool
from triage.cpu_sweep import SweepError
from triage.kube import KubeResult


def event(ms):
    return json.dumps({"message": "request complete", "http.resp.took_ms": ms})


class Local(Cluster):
    def __init__(self):
        super().__init__()
        self.now = 0
        self.active = 0
        self.log = KubeResult(True, "\n".join([event(100), event(110), event(113.5)]))
        self.windows = []

    def monotonic(self):
        return self.now

    def sleep(self, delay):
        self.now += delay
        if self.mode == "interrupt" and self.rolls == 1:
            raise KeyboardInterrupt

    def handle(self, args):
        if args[:2] == ["get", "--raw"]:
            self.now += 3
            if self.rolls == 1:
                self.active += 1
                if self.mode == "replace":
                    self.pod["metadata"]["uid"] = "other"
                if self.mode == "restart":
                    self.pod["status"]["containerStatuses"][1]["restartCount"] = 1
                if self.mode == "probe" and self.active == 2:
                    return KubeResult(False, "")
            return KubeResult(True, "")
        if args[2] == "logs":
            self.windows.append(args[-1])
            assert args[:8] == ["-n", "boutique", "logs", "-l", "app=frontend", "-c", "server", "--tail=-1"]
            return self.log
        if args[2:4] == ["get", "pods"]:
            self.pod["spec"] = deepcopy(self.state.obj["spec"]["template"]["spec"])
        return super().handle(args)


@pytest.fixture
def lab(monkeypatch):
    cluster = Local()
    monkeypatch.setattr(tool, "time", cluster)
    return cluster


def run(lab):
    tool.sweep(lab.runner, ["cartservice"], ["25m"], 1)


def test_one_probe_two_conditional_patches_and_actual_log_window(lab, capsys):
    before = deepcopy(lab.state.obj["spec"])
    run(lab)
    assert lab.active == 8 and lab.rolls == 2 and len(lab.state.patch) == 2
    assert lab.state.obj["spec"] == before
    assert lab.windows == ["--since=25s", "--since=41s", "--since=15s"]
    out = capsys.readouterr().out
    assert "measured pod=True app=True restarts=0" in out
    assert "failed 0/8 median_s 3.0 frontend slow/all 2/3" in out


def test_unready_business_cannot_hide_behind_ready_sidecar(lab, capsys):
    shipper, server = lab.pod["status"]["containerStatuses"]
    shipper.update(ready=True, restartCount=0)
    server.update(ready=False, restartCount=3)
    run(lab)
    text = capsys.readouterr().out
    assert "excluded before probes pod=True app=False restarts=3" in text
    assert "measured" not in text and lab.active == 0


@pytest.mark.parametrize("mode", ["restart", "probe"])
def test_exclude_a_partial_or_unstable_measurement(lab, capsys, mode):
    lab.mode = mode
    run(lab)
    out = capsys.readouterr().out
    assert "excluded" in out and "measured" not in out and "median_s unknown" in out
    assert ("restarts=1" if mode == "restart" else "failed 1/8") in out


def test_replaced_pod_aborts_before_reporting_any_duration(lab, capsys):
    lab.mode = "replace"
    with pytest.raises(SweepError, match="instances changed"):
        run(lab)
    assert "measured" not in capsys.readouterr().out and len(lab.state.patch) == 2


@pytest.mark.parametrize("mode", ["deny", "timeout", "interrupt", "deny_restore", "lost"])
def test_no_baseline_overwrite_for_untouched_service(lab, mode):
    lab.mode = mode
    with pytest.raises(KeyboardInterrupt if mode == "interrupt" else SweepError):
        tool.sweep(lab.runner, ["cartservice", "redis-cart"], ["25m"], 1)
    if mode != "deny_restore":
        assert lab.active == 0
    assert (
        len(lab.state.patch) == {"deny": 0, "timeout": 2, "interrupt": 2, "lost": 1, "deny_restore": 1}[mode]
    )
    assert all("redis-cart" not in repr(args) for args in lab.runner.calls)


@pytest.mark.parametrize(
    "data",
    [
        "",
        event(-1),
        event("0"),
        event(True),
        event(10) + '\n{"message":"request complete"',
        '{"http.resp.took_ms":2}',
    ],
)
def test_log_loss_is_not_a_zero_ratio(lab, data):
    lab.log = KubeResult(True, data)
    assert tool.slow_share(lab.runner, 0) == "unknown"
    lab.log = KubeResult(False, event(1))
    assert tool.slow_share(lab.runner, 0) == "unknown"


@pytest.mark.parametrize(
    "services,limits,delay",
    [
        (["cartservice", "other"], ["25m"], 1),
        (["cartservice"], ["25m", "0"], 0),
        (["frontend", "frontend"], ["25m"], 1),
        (["frontend"], ["25m"], -1),
        (["frontend"], ["25m"], float("nan")),
    ],
)
def test_validate_all_configuration_before_the_first_read(lab, services, limits, delay):
    with pytest.raises(SweepError):
        tool.sweep(lab.runner, services, limits, delay)
    assert not lab.runner.calls


def test_cli_can_never_print_success_after_a_rejected_write(lab, monkeypatch, capsys):
    monkeypatch.setattr(tool, "load_dotenv", lambda: None)
    monkeypatch.setattr(tool, "cfg", lambda key: "sim")
    monkeypatch.setattr(tool, "path_cfg", lambda key: None)
    monkeypatch.setattr(tool, "KubectlRunner", lambda **_: lab.runner)
    lab.mode = "deny"
    assert tool.main(["--services", "cartservice", "--limits", "25m"]) == 1
    out = capsys.readouterr()
    assert "measured" not in out.out and "restore unconfirmed" in out.err and lab.active == lab.rolls == 0


@pytest.mark.parametrize("mode,code", [("probe", 3), ("restart", 3), ("", 0)])
def test_cli_distinguishes_unusable_samples_from_success(lab, monkeypatch, capsys, mode, code):
    monkeypatch.setattr(tool, "load_dotenv", lambda: None)
    monkeypatch.setattr(tool, "cfg", lambda key: "sim")
    monkeypatch.setattr(tool, "path_cfg", lambda key: None)
    monkeypatch.setattr(tool, "KubectlRunner", lambda **_: lab.runner)
    lab.mode = mode
    assert tool.main(["--services", "cartservice", "--limits", "25m"]) == code
    assert ("no eligible samples" in capsys.readouterr().err) == bool(code)
    assert len(lab.state.patch) == 2


class Partial(Local):
    def __init__(self, cause):
        super().__init__()
        self.cause = cause
        self.probed_at = []
        self.wait_values = []

    def handle(self, args):
        if args[:2] == ["get", "--raw"]:
            self.probed_at.append(self.rolls)
        if args[2] == "rollout":
            target = self.state.current()
            current = target["spec"]["template"]["spec"]["containers"][1]["resources"]
            self.wait_values.append((current["limits"]["cpu"], current["requests"]["cpu"]))
            if self.rolls == 0:
                self.rolls += 1
                status = target["status"] = {
                    "observedGeneration": target["metadata"]["generation"],
                    "replicas": 2,
                    "updatedReplicas": 1,
                    "availableReplicas": 1,
                }
                reason = "error: timed out waiting for the condition"
                if self.cause == "stale":
                    status["observedGeneration"] -= 1
                elif self.cause == "zero":
                    status["updatedReplicas"] = 0
                elif self.cause == "healthy":
                    status["availableReplicas"] = 2
                elif self.cause == "permission":
                    reason = "error: forbidden"
                elif self.cause == "progress":
                    reason = 'error: deployment "cartservice" exceeded its progress deadline'
                return KubeResult(False, "", reason, 1, timed_out=self.cause == "client")
            if self.rolls == 1 and self.cause == "restore_timeout":
                self.rolls += 1
                return KubeResult(False, "", "error: timed out waiting for the condition", 1)
        return super().handle(args)


@pytest.mark.parametrize("cause", ["wait", "progress"])
def test_incomplete_rollout_can_continue_only_after_a_clean_recovery(cause, monkeypatch, capsys):
    cluster = Partial(cause)
    monkeypatch.setattr(tool, "time", cluster)
    baseline = deepcopy(cluster.state.obj["spec"])
    assert not tool.sweep(cluster.runner, ["cartservice"], ["5m", "25m"], 1)
    assert cluster.wait_values == [("5m", "5m"), ("300m", "50m"), ("25m", "25m"), ("300m", "50m")]
    assert cluster.probed_at == [0] * 5 + [3] * 8 + [4] * 3
    out = capsys.readouterr().out
    assert "5m excluded incomplete rollout" in out and "25m measured" in out
    assert cluster.state.obj["spec"] == baseline


@pytest.mark.parametrize("cause", ["stale", "permission", "zero", "healthy", "client", "restore_timeout"])
def test_uncertain_rollout_or_unconfirmed_restore_blocks_the_next_level(cause, monkeypatch):
    cluster = Partial(cause)
    monkeypatch.setattr(tool, "time", cluster)
    with pytest.raises(SweepError) as exc:
        tool.sweep(cluster.runner, ["cartservice"], ["5m", "25m"], 1)
    assert cluster.probed_at == [0] * 5
    assert cluster.wait_values == [("5m", "5m"), ("300m", "50m")]
    assert ("restore unconfirmed" in str(exc.value)) == (cause == "restore_timeout")
