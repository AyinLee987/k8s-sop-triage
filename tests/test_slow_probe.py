"""Exercise the exact inline client using a fake clock and transport. No cluster access."""

import datetime as dt
import http.client
import json
import threading
import time

import pytest

from experiments.business import slow_probe as probe

NS = "sop-copy-0567deda1234"
IMAGE = (
    "us-central1-docker.pkg.dev/google-samples/microservices-demo/loadgenerator:v0.10.3"
)


@pytest.mark.parametrize("stage", range(1, 9))
def test_restricted_pod(stage):
    p = probe.pod(NS, stage, IMAGE)
    assert (p["apiVersion"], p["kind"]) == ("v1", "Pod")
    assert p["metadata"] == {
        "name": f"slow-probe-{stage}",
        "namespace": NS,
        "labels": {"study": "sop-copy", "instance": NS, "app": "slow-probe"},
    }
    spec = p["spec"]
    assert spec["restartPolicy"] == "Never" and spec["activeDeadlineSeconds"] == 150
    assert spec["automountServiceAccountToken"] is spec["enableServiceLinks"] is False
    assert not {"volumes", "initContainers", "hostNetwork", "hostPID"} & spec.keys()
    assert spec["securityContext"] == {
        "runAsUser": 1000,
        "runAsGroup": 1000,
        "runAsNonRoot": True,
        "seccompProfile": {"type": "RuntimeDefault"},
    }
    (client,) = spec["containers"]
    assert client["name"] == "slow-probe"
    assert client["image"] == IMAGE and client["imagePullPolicy"] == "Never"
    assert not {"volumeMounts", "env", "envFrom", "ports"} & client.keys()
    assert client["securityContext"] == {
        "allowPrivilegeEscalation": False,
        "privileged": False,
        "readOnlyRootFilesystem": True,
        "capabilities": {"drop": ["ALL"]},
    }
    assert client["resources"]["limits"] == {"cpu": "200m", "memory": "128Mi"}
    assert client["command"][:-1] == ["python3", "-I", "-B", "-u", "-c"]
    assert client["command"][-1].endswith("_worker(24, 3730000000)\n")
    compile(client["command"][-1], "<probe>", "exec")


@pytest.mark.parametrize("stage", [True, -1, 0, 9, 1.0, "1"])
def test_invalid_stage(stage):
    with pytest.raises(ValueError):
        probe.pod(NS, stage, IMAGE)


def test_no_live_namespace_or_arbitrary_image():
    with pytest.raises(ValueError):
        probe.pod("boutique", 1, IMAGE)
    with pytest.raises(ValueError):
        probe.pod(NS, 1, "other:latest")


def test_client_observes_the_body_without_following_or_retrying(monkeypatch, capsys):
    epoch = int(dt.datetime(2026, 12, 28, tzinfo=dt.UTC).timestamp()) * 1_000_000_000
    now = 0
    sent, closed = [], []

    def sleep(seconds):
        nonlocal now
        now += round(seconds * 1e9)
        # A delayed dispatch should not shift subsequent deadlines.
        if len(sent) == 1:
            now += 100_000_001

    class Thread:
        def __init__(self, target, args):
            self.target, self.args = target, args

        def start(self):
            self.target(*self.args)

        def join(self):
            pass

    class Connection:
        def __init__(self, host, port, timeout):
            assert (host, port) == ("frontend", 80) and 0 < timeout < 150
            self.seq = len(sent) + 1

        def request(self, method, path):
            nonlocal now
            sent.append((now, method, path))
            now += 5_000_000
            if self.seq == 3:
                raise TimeoutError("sensitive request ID")

        def getresponse(self):
            self.status = {2: 302, 5: 500}.get(self.seq, 200)
            self.headers = {"Location": "http://external.invalid/sensitive"}
            return self

        def read(self):
            nonlocal now
            now += 175_000_000
            if self.seq == 4:
                raise http.client.IncompleteRead(b"sensitive partial body")
            return b"sensitive body"

        def close(self):
            closed.append(self.seq)

    with monkeypatch.context() as patch:
        patch.setattr(http.client, "HTTPConnection", Connection)
        patch.setattr(threading, "Thread", Thread)
        patch.setattr(time, "monotonic_ns", lambda: now)
        patch.setattr(time, "sleep", sleep)
        patch.setattr(time, "time_ns", lambda: epoch + now)
        probe._worker(probe.COUNT, probe.PERIOD_NS)

    out, err = capsys.readouterr()
    assert not err and "sensitive" not in out and "OLJCESPC7Z" not in out
    assert sent == [
        (
            i * 3_730_000_000 + (100_000_001 if i == 1 else 0),
            "GET",
            "/product/OLJCESPC7Z",
        )
        for i in range(24)
    ]
    assert closed == list(range(1, 25))
    result = probe.parse(out)
    assert result["start_utc"] == "2026-12-28T00:00:00.000000Z"
    assert result["end_utc"] == "2026-12-28T00:01:25.970000Z"
    assert result["attempts"] == 24 and result["missed"] == 0
    assert result["failed"] == 4 and result["late"] == 1 and not result["valid"]
    assert result["median_ms"] == 180 and result["slow"] == 20
    assert result["max_late_ms"] == 100.000001
    assert [(r["status"], r["error"]) for r in result["rows"][:5]] == [
        (200, None),
        (302, None),
        (None, "timeout"),
        (200, "request"),
        (500, None),
    ]
    assert json.loads(json.dumps(result, allow_nan=False)) == result


def sample(seq, **overrides):
    return json.dumps(
        {
            "seq": seq,
            "start_utc": "2026-12-28T00:00:00.000000Z",
            "end_utc": "2026-12-28T00:00:00.200000Z",
            "late_ns": 100_000_000,
            "elapsed_ns": 180_000_000 if seq <= 12 else 179_999_999,
            "status": 200,
            "error": None,
            **overrides,
        }
    )


def test_boundaries_permuted_and_prefixed_lines():
    log = "\n".join(
        "2026-12-29T12:34:56.123456789Z " + sample(i) for i in range(24, 0, -1)
    )
    result = probe.parse(log + "\n")
    assert result["valid"] and result["late"] == 0 and result["max_late_ms"] == 100
    assert result["slow"] == 12 and result["median_ms"] == 179.9999995
    assert [r["seq"] for r in result["rows"]] == list(range(1, 25))
    assert result["end_utc"] == "2026-12-28T00:00:00.200000Z"


@pytest.mark.parametrize(
    "last", ["", sample(24, status=201), sample(24, late_ns=100_000_001)]
)
def test_each_disqualifier_is_sufficient(last):
    result = probe.parse("\n".join([sample(i) for i in range(1, 24)] + [last]))
    assert not result["valid"]
    assert result["missed"] + result["failed"] + result["late"] == 1


def test_empty_or_failed_logs_have_no_success_median():
    result = probe.parse("")
    assert result["missed"] == 24 and not result["valid"]
    assert result["start_utc"] is result["end_utc"] is result["median_ms"] is None
    assert probe.parse(sample(3, status=503))["median_ms"] is None


@pytest.mark.parametrize(
    "bad",
    [
        "not a reading",
        sample(1) + "\n" + sample(1),
        sample(0),
        sample(True),
        sample(25),
        sample(1, status=None),
        sample(1, late_ns=-1),
        sample(1, elapsed_ns=float("nan")),
        sample(1, start_utc="yesterday"),
        sample(1, end_utc="2026-12-27T01:00:00.000000Z"),
        sample(1, extra="sensitive"),
        sample(1, error="sensitive"),
    ],
)
def test_reject_bad_or_unexpected_data(bad):
    with pytest.raises(ValueError) as exc:
        probe.parse(bad)
    assert "sensitive" not in str(exc.value)
