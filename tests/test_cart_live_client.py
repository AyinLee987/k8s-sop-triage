"""Synthetic Redis replies and gRPC events. No image, cluster, or network access."""

import inspect
import json
import socket
import sys
import time
from types import SimpleNamespace

import pytest

from experiments.business import cart_live_client as client

NS = "sop-copy-01234567abcd"
IPS = ("10.244.0.17", "10.244.0.18")


@pytest.mark.parametrize("stage", range(1, 10))
def test_manifest(stage):
    pod = client.pod(NS, stage, IPS)
    assert pod["metadata"] == {
        "name": f"cart-check-{stage}",
        "namespace": NS,
        "labels": {"app": "cart-check", "study": "sop-copy", "instance": NS},
    }
    (container,) = pod["spec"]["containers"]
    command = container["command"]
    assert command[:-1] == ["python", "-B", "-u", "-c"]
    assert ("AddItem" in command[-1]) == (stage == 1)
    compile(command[-1], "<cart>", "exec")
    expected = client.catalog.pod(NS, stage, IPS)
    expected["spec"]["containers"][0]["command"][-1] = command[-1]
    assert pod["spec"] == expected["spec"]
    script = inspect.getsource(client._reads)
    if stage == 1:
        script += inspect.getsource(client._seed)
    script += inspect.getsource(client._worker)
    name = "_seed" if stage == 1 else "None"
    assert (
        command[-1]
        == script
        + f"\n_worker({IPS!r}, {stage}, {name}, {client.COMMANDS!r}, 24, 2300000000)\n"
    )


@pytest.mark.parametrize(
    "params",
    [
        ("boutique", 1, IPS),
        (NS, 0, IPS),
        (NS, 10, IPS),
        (NS, True, IPS),
        (NS, 1, (IPS[0], IPS[0])),
        (NS, 1, (IPS[0], "127.0.0.1")),
        (NS, 1, ("example.com", IPS[1])),
    ],
)
def test_reject_unsafe(params):
    with pytest.raises(ValueError):
        client.pod(*params)


def frame(body):
    return b"$" + str(len(body)).encode() + b"\r\n" + body + b"\r\n"


def redis(monkeypatch, replies):
    stream = iter(replies)
    sent = []

    class Socket:
        def __init__(self, family, kind):
            assert (family, kind) == (socket.AF_INET, socket.SOCK_STREAM)
            self.reply = next(stream)

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def settimeout(self, t):
            assert 0 < t <= 5

        def connect(self, addr):
            assert addr == (IPS[1], 6379)

        def sendall(self, data):
            assert data == b"*2\r\n$4\r\nINFO\r\n$12\r\ncommandstats\r\n"
            sent.append(data)

        def recv(self, n):
            assert 0 < n <= 65538
            if self.reply is None:
                raise TimeoutError("private address")
            take = min(n, 7)
            out, self.reply = self.reply[:take], self.reply[take:]
            return out

    monkeypatch.setattr(socket, "socket", Socket)
    return sent


def stats(n):
    return frame(
        (
            "# Commandstats\r\ncmdstat_info:calls=99,usec=4\r\n"
            f"cmdstat_hmget:calls={n},usec=31,usec_per_call=1.20\r\n"
            "cmdstat_hset:calls=1,usec=1\r\n"
        ).encode()
    )


def test_command_filter(monkeypatch):
    body = b"# Commandstats\r\n" + b"".join(
        f"cmdstat_{name.lower()}:calls={i + 1},usec=0\r\n".encode()
        for i, name in enumerate(client.COMMANDS)
    )
    sent = redis(monkeypatch, [frame(body)])
    assert client._reads(IPS[1], client.COMMANDS) == [1, 2, 3, 4, 5]
    assert len(sent) == 1


@pytest.mark.parametrize(
    "reply",
    [
        b"",
        b"$65537\r\n",
        b"$-1\r\n",
        b"-ERR private\r\n",
        stats(2)[:-1],
        frame(b"# Commandstats\r\ncmdstat_set:calls=20\r\n"),
        frame(b"# Commandstats\r\ncmdstat_get:calls=3\r\ncmdstat_get:calls=4\r\n"),
        frame(b"# Commandstats\r\ncmdstat_hget:calls=bad\r\n"),
    ],
)
def test_corrupt_or_oversized_reply(monkeypatch, reply):
    redis(monkeypatch, [reply])
    with pytest.raises(ValueError):
        client._reads(IPS[1], client.COMMANDS)


def run(monkeypatch, stage=1, fault=None):
    now = 0
    ticks = []
    outputs = []
    writes = []
    item = SimpleNamespace(product_id="OLJCESPC7Z", quantity=1)
    user = "lab-cart-check"

    def advance(n):
        nonlocal now
        now += n

    def sleep(s):
        advance(round(s * 1e9))
        if len(ticks) == 2 and fault == "late":
            advance(100_000_001)

    class Pool:
        def __init__(self, max_workers):
            assert max_workers >= 3

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def submit(self, fn, *args):
            value = fn(*args)
            return SimpleNamespace(result=lambda: value)

    class Channel:
        def __init__(self, address, options):
            assert address == f"ipv4:{IPS[0]}:7070"
            assert dict(options) == {
                "grpc.enable_retries": 0,
                "grpc.enable_http_proxy": 0,
            }

        def __enter__(self):
            return self

        def __exit__(self, *_):
            assert self.callback is None

        def subscribe(self, fn, try_to_connect):
            assert try_to_connect
            self.callback = fn
            fn("CONNECTING")
            advance(17_000_000)
            fn("READY")

        def unsubscribe(self, fn):
            assert self.callback is fn
            self.callback = None

        def unary_unary(self, path):
            if path == "/hipstershop.CartService/AddItem":
                assert stage == 1
                return self.add
            assert path == "/hipstershop.CartService/GetCart"
            return self.read

        def add(self, request, timeout, wait_for_ready):
            assert request == (user, item) and timeout == 5 and not wait_for_ready
            assert not writes and not ticks
            writes.append(request)
            advance(6_000_000)
            if fault == "seed":
                raise RuntimeError("sensitive")
            return b""

        def read(self, request, timeout, wait_for_ready):
            assert request == user and timeout == 5 and not wait_for_ready
            i = len(ticks)
            assert len(sent) == int(i > 0)
            ticks.append(now)
            advance(100_000_000 + int(i > 12))
            if i == 0 and fault == "warmup":
                return SimpleNamespace(user_id=user, items=[])
            if i == 4:
                if fault == "reconnect":
                    self.callback("IDLE")
                    self.callback("CONNECTING")
                    self.callback("READY")
                if fault == "failed":
                    raise RuntimeError("sensitive")
                if fault == "extra":
                    return SimpleNamespace(user_id=user, items=[item, item])
                if fault == "id":
                    return SimpleNamespace(user_id="private", items=[item])
                if fault == "quantity":
                    return SimpleNamespace(
                        user_id=user,
                        items=[SimpleNamespace(product_id=item.product_id, quantity=2)],
                    )
            return SimpleNamespace(user_id=user, items=[item])

    pb = SimpleNamespace(
        CartItem=SimpleNamespace,
        AddItemRequest=lambda user_id, item: SimpleNamespace(
            SerializeToString=lambda: (user_id, item)
        ),
        GetCartRequest=lambda user_id: SimpleNamespace(
            SerializeToString=lambda: user_id
        ),
        Cart=SimpleNamespace(FromString=lambda r: r),
    )
    grpc = SimpleNamespace(
        insecure_channel=Channel,
        RpcError=RuntimeError,
        ChannelConnectivity=SimpleNamespace(READY="READY"),
    )
    with monkeypatch.context() as patch:
        sent = redis(patch, [stats(8), None if fault == "timeout" else stats(32)])
        patch.setitem(sys.modules, "grpc", grpc)
        patch.setitem(sys.modules, "demo_pb2", pb)
        patch.setitem(
            sys.modules,
            "google.protobuf.message",
            SimpleNamespace(DecodeError=ValueError),
        )
        patch.setitem(
            sys.modules, "concurrent.futures", SimpleNamespace(ThreadPoolExecutor=Pool)
        )
        patch.setattr(time, "monotonic_ns", lambda: now)
        patch.setattr(time, "sleep", sleep)
        patch.setattr(
            client, "print", lambda text, flush: outputs.append(text), raising=False
        )
        client._worker(
            IPS,
            stage,
            client._seed if stage == 1 else None,
            client.COMMANDS,
            24,
            2_300_000_000,
        )
    assert len(writes) == int(stage == 1)
    (output,) = outputs
    assert not any(
        s in output for s in (*IPS, user, item.product_id, "private", "sensitive")
    )
    parsed = client.parse("2026-12-30T12:34:56.789123456Z " + output)
    assert json.loads(json.dumps(parsed, allow_nan=False)) == parsed
    return parsed, ticks, json.loads(output)


@pytest.mark.parametrize("stage", [1, 2, 9])
def test_warmed_single_channel(monkeypatch, stage):
    result, ticks, _ = run(monkeypatch, stage)
    assert result["valid"] and result["channel_ok"] and result["redis_ok"]
    assert result["seed_ms"] == (6 if stage == 1 else None)
    assert result["ready_ms"] == 17 and result["warmup_ms"] == 100
    assert result["redis_reads"] == result["redis_delta"]["HMGET"] == 24
    assert len(ticks) == 25 and ticks[1:] == [
        ticks[1] + i * 2_300_000_000 for i in range(24)
    ]
    assert result["slow"] == 12 and result["median_ms"] == 100.0000005
    assert result["missed"] == result["failed"] == result["late"] == 0


@pytest.mark.parametrize(
    "fault",
    [
        "seed",
        "warmup",
        "reconnect",
        "failed",
        "extra",
        "id",
        "quantity",
        "late",
        "timeout",
    ],
)
def test_disqualify(monkeypatch, fault):
    result, ticks, _ = run(monkeypatch, fault=fault)
    assert not result["valid"]
    if fault in ("seed", "warmup"):
        assert result["missed"] == 24
    else:
        assert len(ticks) == 25
        if fault == "reconnect":
            assert result["ready_events"] == 2 and result["ready_losses"] == 1
        elif fault == "late":
            assert result["late"] == 1 and result["max_late_ms"] == 100.000001
        elif fault == "timeout":
            assert not result["redis_ok"] and result["redis_reads"] is None
        else:
            assert result["failed"] == 1


def test_rollback_even_when_total_matches(monkeypatch):
    _, _, v = run(monkeypatch)
    v[5][0] = 1
    v[6][3] += 1
    result = client.parse(json.dumps(v))
    assert result["redis_reads"] == 24 and not result["valid"]
    v[5][0] = 0
    assert not client.parse(json.dumps(v))["valid"]
    v[6][3] -= 1
    v[-1][-1][2] = 100_000_000
    assert client.parse(json.dumps(v))["valid"]
    v[-1].pop()
    assert not client.parse(json.dumps(v))["valid"]
    v[-1].append(v[-1][-1])
    with pytest.raises(ValueError):
        client.parse(json.dumps(v))


@pytest.mark.parametrize(
    "text",
    ["", "private", "{}", '["private"]', "[2,null,null,1,0,null,null,[[1,2,3,1]]]"],
)
def test_reject_malformed(text):
    with pytest.raises(ValueError) as err:
        client.parse(text)
    assert "private" not in str(err.value)
