"""R447. Exercise local write timing with synthetic HTTP/2 frames, no sockets."""

import asyncio
from types import SimpleNamespace

import pytest

from experiments.business import cart_stall_worker as worker
from experiments.business import stall_health as health


def frame(kind, flags, stream, payload):
    return (
        len(payload).to_bytes(3, "big")
        + bytes([kind, flags])
        + stream.to_bytes(4, "big")
        + payload
    )


PING = frame(6, 0, 0, bytes(8))


def make_probe():
    pipe = SimpleNamespace(snapshot=lambda: (1, [1], 0), pending=0)
    return health.Probe(pipe, SimpleNamespace(RpcError=OSError))


@pytest.mark.parametrize("flag", ["ROUTES", "HISTORY"])
def test_exclusive_overlap_arms(monkeypatch, flag):
    for mode in ("HISTORY", "ROUTES", "OVERLAP"):
        monkeypatch.delenv(mode, raising=False)
    with pytest.raises(ValueError):
        worker.routed("HBAbaDE")
    monkeypatch.setenv("OVERLAP", "1")
    assert not worker.routed("HBAbaDE")
    with pytest.raises(ValueError):
        worker.routed("C")
    monkeypatch.setenv(flag, "1")
    with pytest.raises(ValueError, match="mutually exclusive"):
        worker.routed("H")


def test_real_data_write_precedes_sent_even_if_response_blocked(monkeypatch, capsys):
    async def play():
        probe = make_probe()
        traces = []
        partial, released = asyncio.Event(), asyncio.Event()
        now = 300_000_000
        monkeypatch.setattr(worker, "clock", lambda: now)
        monkeypatch.setattr(health, "clock", lambda: now)

        async def check(body, timeout, metadata):
            assert body == b"" and timeout == 3
            trace = dict(metadata)["traceparent"].split("-")[1]
            assert len(bytes.fromhex(trace)) == 16
            traces.append(trace)
            if len(traces) == 1:
                # Warm-up, including a split preface and coalesced frames.
                probe.append((1, "request", health.PREFACE[:7], 0, 10))
                msg = health.PREFACE[7:] + PING + frame(1, 4, 1, b"headers")
                probe.append((1, "request", msg + frame(0, 1, 1, bytes(5)), 0, 100))
            else:
                header = frame(1, 4, 3, b"headers")
                data = frame(0, 0, 3, bytes(2)) + frame(0, 1, 3, bytes(3))
                probe.append((1, "request", PING + header + data[:-1], 0, now))
                probe.append((1, "reply", PING, 0, now))
                partial.set()
                await released.wait()
            return b"\x08\x01"

        probe.check = check
        warm = await probe.start(0)
        assert (await warm)["serving"]
        stdin, pings = asyncio.StreamReader(), asyncio.StreamReader()
        t = worker.Trial(1, "1" * 32)
        assert t.inspect(1, True, t.command, 0)
        written = []
        sink = SimpleNamespace(write=written.append, drain=lambda: asyncio.sleep(0))
        t.gate.set_result((sink, t.command))
        stdin.feed_data(b"OK 1\n")
        task = asyncio.create_task(t.control(stdin, pings, sink, health=probe))
        await partial.wait()
        assert written == [t.command, worker.PING + t.echo]
        assert capsys.readouterr().out == "ARM 1\n"
        assert not t.release.is_set() and not probe.written.done()
        probe.append((1, "request", b"\x00" + PING, 0, now + 750_000))
        await t.release.wait()
        assert capsys.readouterr().out == "SENT 1\n"
        assert not task.done() and not released.is_set()
        now += 275_000_000
        pings.feed_data(t.echo)
        t.inspect(1, False, worker.NULLS, now)
        stdin.feed_data(b"DONE 1\n")
        released.set()
        await task
        assert t.result()["clean"] and probe.stable()
        assert len(set(traces)) == 2 and traces[-1] != "1" * 32
        assert t.health == {
            "trace": traces[-1],
            "sent_ns": 750_000,
            "elapsed_ns": 274_250_000,
            "code": "OK",
            "serving": True,
        }
        probe.pipe.pending = 1
        assert not probe.stable()
        probe.pipe.pending = 0
        probe.pipe.snapshot = lambda: (2, [2], 0)
        assert not probe.stable()

    asyncio.run(asyncio.wait_for(play(), 2))


@pytest.mark.parametrize(
    "link,msg",
    [
        (1, PING),
        (2, PING),
        (1, frame(0, 1, 1, bytes(5))),
        (1, frame(1, 4, 3, b"wrong stream")),
        (1, frame(1, 4, 1, b"x") * 2),
        (1, frame(1, 4, 1, b"x") + frame(0, 1, 1, b"nonempty")),
    ],
)
def test_reject_retries_missing_or_wrong_health_call(link, msg):
    async def play():
        probe = make_probe()

        async def check(*args, **kwargs):
            probe.append((link, "request", health.PREFACE + msg, 0, 23))
            return b"\x08\x01"

        probe.check = check
        with pytest.raises(RuntimeError):
            await probe.start(0)

    asyncio.run(play())


def test_status_and_latency_are_separate():
    assert health.serving(b"\x08\x01")
    for raw in (b"", b"\x08\x00", b"\x08\x02", b"\x08\x03"):
        assert not health.serving(raw)
    with pytest.raises(ValueError):
        health.serving(b"\x10\x01")


@pytest.mark.parametrize("code", ["OK", "UNAVAILABLE"])
def test_unhealthy_reply_keeps_actual_code_and_timing(monkeypatch, code):
    class RpcError(OSError):
        def code(self):
            return SimpleNamespace(name="UNAVAILABLE")

    async def play():
        probe = make_probe()
        monkeypatch.setattr(health, "clock", lambda: 80)

        async def check(*args, **kwargs):
            request = health.PREFACE + frame(1, 4, 1, b"x") + frame(0, 1, 1, bytes(5))
            probe.append((1, "request", request, 0, 22))
            if code != "OK":
                raise RpcError
            return b"\x08\x02"

        probe.check = check
        task = await probe.start(10)
        report = await task
        assert report["code"] == code and not report["serving"]
        assert report["sent_ns"] == 12 and report["elapsed_ns"] == 58

    asyncio.run(play())
