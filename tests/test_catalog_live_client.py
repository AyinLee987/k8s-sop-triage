"""Run the exact in-Pod program with a synthetic clock, protobuf and gRPC transport."""

import inspect
import json
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from experiments.business import catalog_live_client as client

NS = "sop-copy-01234567abcd"
IPS = ("10.244.0.17", "10.244.0.18")


@pytest.mark.parametrize("stage", range(1, 10))
def test_restricted_pod(stage):
    pod = client.pod(NS, stage, IPS)
    assert pod["metadata"] == {
        "name": f"catalog-check-{stage}",
        "namespace": NS,
        "labels": {"study": "sop-copy", "instance": NS, "app": "catalog-check"},
    }
    spec = pod["spec"]
    assert not {"volumes", "hostPID", "hostNetwork", "initContainers"} & spec.keys()
    assert spec["enableServiceLinks"] is spec["automountServiceAccountToken"] is False
    assert spec["activeDeadlineSeconds"] == 150 and spec["restartPolicy"] == "Never"
    assert spec["securityContext"] == {
        "runAsNonRoot": True,
        "runAsGroup": 1000,
        "runAsUser": 1000,
        "seccompProfile": {"type": "RuntimeDefault"},
    }
    (c,) = spec["containers"]
    assert c["name"] == "client" and c["imagePullPolicy"] == "Never"
    assert (
        c["image"]
        == "us-central1-docker.pkg.dev/google-samples/microservices-demo/recommendationservice:v0.10.3"
    )
    assert not {"volumeMounts", "env", "envFrom", "ports", "workingDir"} & c.keys()
    assert c["command"][:-1] == ["python", "-B", "-u", "-c"]
    assert c["securityContext"] == {
        "allowPrivilegeEscalation": False,
        "privileged": False,
        "readOnlyRootFilesystem": True,
        "capabilities": {"drop": ["ALL"]},
    }
    compile(c["command"][-1], "<lab-client>", "exec")


@pytest.mark.parametrize("stage", [0, 10, True, 1.0, "1"])
def test_invalid_stage(stage):
    with pytest.raises(ValueError):
        client.pod(NS, stage, IPS)


@pytest.mark.parametrize(
    "other",
    [
        IPS[0],
        "10.244.0.0",
        "10.244.0.1",
        "10.244.0.255",
        "10.244.1.2",
        "127.0.0.1",
        "localhost",
        "10.244.0.2:3550",
        "::1",
        0,
        "10.244.0.2\n",
    ],
)
def test_forbid_other_addresses(other):
    with pytest.raises(ValueError):
        client.pod(NS, 1, (IPS[0], other))


def test_namespace_and_target_count():
    for ns, ips in [("boutique", IPS), (NS, IPS[:1]), (NS, list(IPS))]:
        with pytest.raises(ValueError):
            client.pod(ns, 1, ips)


def run(monkeypatch, failure=None):
    emitted = []
    closed = []
    starts = {}
    both = threading.Barrier(2, timeout=3)
    done = threading.Semaphore(0)
    local = threading.local()
    now = 0

    def monotonic():
        elapsed = getattr(local, "elapsed", 0)
        local.elapsed = 0
        return now + elapsed

    def sleep(seconds):
        nonlocal now
        # Only advance after both workers have emitted the previous pair.
        assert done.acquire(timeout=3) and done.acquire(timeout=3)
        now += round(seconds * 1e9)
        if now == 2_300_000_000 and failure == "late":
            now += 100_000_001

    def save(line, *, flush):
        assert flush
        emitted.append(line)
        if json.loads(line)[1] > 0:
            done.release()

    class Channel:
        def __init__(self, address, *, options):
            assert dict(options) == {
                "grpc.enable_retries": 0,
                "grpc.enable_http_proxy": 0,
            }
            assert address in {f"ipv4:{ip}:3550" for ip in IPS}
            assert address not in starts
            starts[address] = []
            self.calls = starts[address]
            self.address = address

        def result(self, timeout):
            assert timeout == 8
            both.wait()
            local.elapsed = 15_000_000
            if failure == "ready" and IPS[0] in self.address:
                raise TimeoutError("private target")

        def unary_unary(self, path):
            assert path == "/hipstershop.ProductCatalogService/GetProduct"
            return self.rpc

        def rpc(self, request, *, timeout, wait_for_ready):
            assert request == b"OLJCESPC7Z" and timeout == 5 and wait_for_ready is False
            both.wait()
            seq = len(self.calls)
            self.calls.append(now)
            local.elapsed = 100_000_000 + int(IPS[1] in self.address)
            if IPS[0] in self.address:
                if (seq == 0 and failure == "warmup") or (
                    seq == 2 and failure == "wrong"
                ):
                    return b"private product"
                if seq == 3 and failure == "rpc":
                    raise RuntimeError("private message")
            return request

        def close(self):
            closed.append(self.address)

    grpc = SimpleNamespace(
        insecure_channel=Channel,
        channel_ready_future=lambda ch: ch,
        FutureTimeoutError=TimeoutError,
        RpcError=RuntimeError,
    )
    pb = SimpleNamespace(
        GetProductRequest=lambda id: SimpleNamespace(SerializeToString=id.encode),
        Product=SimpleNamespace(FromString=lambda b: SimpleNamespace(id=b.decode())),
    )
    script = client.pod(NS, 1, IPS)["spec"]["containers"][0]["command"][-1]
    assert (
        script
        == inspect.getsource(client._worker) + f"\n_worker({IPS!r}, 24, 2300000000)\n"
    )
    with monkeypatch.context() as patch:
        patch.setitem(sys.modules, "grpc", grpc)
        patch.setitem(sys.modules, "demo_pb2", pb)
        patch.setitem(
            sys.modules,
            "google.protobuf.message",
            SimpleNamespace(DecodeError=ValueError),
        )
        patch.setattr(time, "monotonic_ns", monotonic)
        patch.setattr(time, "sleep", sleep)
        patch.setattr(client, "print", save, raising=False)
        client._worker(IPS, 24, 2_300_000_000)
    assert sorted(closed) == sorted(starts) and len(starts) == 2
    text = "\n".join(
        "2026-12-29T12:34:56.789123456Z " + line for line in reversed(emitted)
    )
    assert not any(x in text for x in (*IPS, "OLJCESPC7Z", "private"))
    result = client.parse(text)
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    return result, starts


def test_paired_schedule_excludes_warmup(monkeypatch):
    result, starts = run(monkeypatch)
    assert result["valid"]
    for calls in starts.values():
        assert calls == [0] + [i * 2_300_000_000 for i in range(24)]
    for side in "AB":
        row = result[side]
        assert row["ready_ok"] and row["warmup_ok"] and row["valid"]
        assert row["ready_ms"] == 15
        assert (
            row["warmup_ms"] == row["median_ms"] == (100 if side == "A" else 100.000001)
        )
        assert row["attempts"] == 24 and row["slow"] == (0 if side == "A" else 24)
        assert row["failed"] == row["missed"] == row["late"] == 0
        assert [r["seq"] for r in row["rows"]] == list(range(1, 25))


@pytest.mark.parametrize("failure", ["ready", "warmup", "wrong", "rpc", "late"])
def test_exclusions(monkeypatch, failure):
    result, starts = run(monkeypatch, failure)
    assert not result["valid"]
    if failure in ("ready", "warmup"):
        assert result["A"]["missed"] == result["B"]["missed"] == 24
        assert not result["A"][failure + "_ok"]
    else:
        assert all(len(seq) == 25 for seq in starts.values())  # no retry
        if failure == "late":
            assert result["A"]["late"] == 1 and result["A"]["max_late_ms"] == 100.000001
            assert result["A"]["rows"][2]["late_ms"] == 0
        else:
            assert result["A"]["failed"] == 1 and result["B"]["valid"]


def test_incomplete_log_and_late_boundary():
    rows = [
        json.dumps([s, n, 1, 100_000_000 if n > 0 else 0, True])
        for s in "AB"
        for n in range(-1, 25)
    ]
    assert client.parse("\n".join(rows))["valid"]
    assert not client.parse("\n".join(rows[1:]))["valid"]
    partial = client.parse("\n".join(rows[:-1]))
    assert not partial["valid"] and partial["B"]["missed"] == 1
    assert not client.parse("")["valid"]


@pytest.mark.parametrize(
    "line",
    [
        "private",
        "{}",
        '["A",1,1,0,true,"private"]',
        '["A",1,1,0,true]\n["A",1,1,0,true]',
        '["C",1,1,0,true]',
        '["A",true,1,0,true]',
        '["A",25,1,0,true]',
        '["A",0,1,1,true]',
        '["B",1,-1,0,true]',
        '["B",1,1,NaN,true]',
        '["B",1,1,0,1]',
    ],
)
def test_bad_record(line):
    with pytest.raises(ValueError) as exc:
        client.parse(line)
    assert "private" not in str(exc.value)
