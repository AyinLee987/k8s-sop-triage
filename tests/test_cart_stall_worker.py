"""Fragmented synthetic RESP messages in memory, with no Docker or sockets."""

import asyncio

import pytest

from experiments.business import cart_stall_worker as worker


class Writer:
    def __init__(self, emit):
        self.write = emit
        self.closed = False

    async def drain(self):
        pass

    def close(self):
        self.closed = True

    def is_closing(self):
        return self.closed


@pytest.mark.parametrize("host", ["redis", "relay"])
def test_last_fragment_waits_for_ok_and_probe_round_trip_is_separate(
    monkeypatch, capsys, host
):
    async def play():
        stdin, client, cache, pings = (asyncio.StreamReader() for _ in range(4))
        trial = worker.Trial(7, "a" * 32)
        proxy = worker.Cache(host)
        proxy.active = trial
        messages = []
        times = iter(
            [
                1,
                2,
                3,
                30_000_003,
                30_000_003,
                300_000_003,
                300_040_003,
                301_000_003,
                303_000_003,
                306_000_003,
                570_000_003,
            ]
        )
        monkeypatch.setattr(worker, "clock", lambda: next(times))

        async def connect(*args):
            assert args == (host, 6379)
            return cache, Writer(messages.append)

        monkeypatch.setattr(asyncio, "open_connection", connect)
        reply = []
        relay = asyncio.create_task(proxy.relay(client, Writer(reply.append)))
        probe = []
        controls = asyncio.create_task(
            trial.control(stdin, pings, Writer(probe.append))
        )
        client.feed_data(trial.command[:-1])
        while not messages:
            await asyncio.sleep(0)
        assert messages == [trial.command[:-1]]
        assert not trial.gate.done()
        cache.feed_data(b"+OK\r\n")
        while not reply:
            await asyncio.sleep(0)
        client.feed_data(trial.command[-1:])
        await trial.gate
        await asyncio.sleep(0)
        assert capsys.readouterr().out == "ARM 7\n"
        assert len(messages) == 1 and not probe
        stdin.feed_data(b"OK 7\n")
        await trial.release.wait()
        assert b"".join(messages) == trial.command
        assert probe == [b"*2\r\n$4\r\nPING\r\n$33\r\np" + b"a" * 32 + b"\r\n"]
        assert capsys.readouterr().out == "SENT 7\n"
        pings.feed_data(trial.echo)
        while not hasattr(trial, "pong"):
            await asyncio.sleep(0)
        cache.feed_data(worker.NULLS[:-1])
        while len(reply) < 2:
            await asyncio.sleep(0)
        assert trial.received is None
        cache.feed_data(worker.NULLS[-1:])
        while trial.received is None:
            await asyncio.sleep(0)
        assert not controls.done()
        stdin.feed_data(b"DONE 7\n")
        await controls
        assert trial.result() == {
            "clean": True,
            "ack_ms": 30.0,
            "control_ms": 300.0,
            "round_ms": 6.0,
            "ping_ms": 0.96,
            "skew_ms": 0.04,
        }
        assert b"".join(reply) == b"+OK\r\n" + worker.NULLS
        client.feed_eof()
        await relay
        assert not proxy.clients

    asyncio.run(asyncio.wait_for(play(), 2))


@pytest.mark.parametrize(
    "issue",
    ["other_link", "repeated_command", "extra_reply", "bad_echo", "early_reply"],
)
def test_bad_association_never_clean(issue):
    async def play():
        t = worker.Trial(1, "f" * 32)
        assert not t.inspect(1, True, t.command[:-1], 0)
        assert not t.inspect(2, True, t.command[-1:], 0)
        assert t.inspect(1, True, t.command[-1:], 0)
        t.gate.set_result(None)
        t.sent = t.ping_sent = 300_000_000
        t.ack = 5
        t.pong = 305_000_000
        t.echo_ok = issue != "bad_echo"
        t.inspect(
            2 if issue == "other_link" else 1,
            False,
            worker.NULLS,
            1 if issue == "early_reply" else t.pong,
        )
        if issue == "repeated_command":
            assert not t.inspect(1, True, t.command, t.pong)
        if issue == "extra_reply":
            t.inspect(2, False, worker.NULLS, t.pong)
        assert not t.result()["clean"]
        if issue == "other_link":
            assert t.result()["round_ms"] is None

    asyncio.run(play())


@pytest.mark.parametrize("line", [b"OK 2\n", b"DONE 1\n", b""])
def test_incorrect_ack_cannot_release(line, capsys):
    async def play():
        r = asyncio.StreamReader()
        r.feed_data(line)
        r.feed_eof()
        t = worker.Trial(1, "2" * 32)
        t.gate.set_result((None, b"x"))
        with pytest.raises(RuntimeError, match="out-of-order"):
            await t.control(r, None, None)
        assert not t.release.is_set()
        assert capsys.readouterr().out == "ARM 1\n"

    asyncio.run(play())


def test_routes_are_opt_in_and_exclude_history(monkeypatch):
    monkeypatch.delenv("HISTORY", raising=False)
    monkeypatch.delenv("ROUTES", raising=False)
    assert not worker.routed("HABH")
    assert worker.Cache().host == "redis"
    with pytest.raises(ValueError):
        worker.routed("HCBAH")
    monkeypatch.setenv("ROUTES", "1")
    assert worker.routed("HCBAH")
    monkeypatch.setenv("HISTORY", "1")
    with pytest.raises(ValueError, match="mutually exclusive"):
        worker.routed("HABH")


@pytest.mark.parametrize("reply", [b"+PONG\r\n", b"+OK\r\n", b""])
def test_probe_warmup_and_connection_checks(reply):
    async def play():
        sent = []
        r, w = asyncio.StreamReader(), Writer(sent.append)
        if reply:
            r.feed_data(reply)
        else:
            r.feed_eof()
        if reply == b"+PONG\r\n":
            await worker.warm_ping(r, w)
            assert worker.connected((r, w))
            w.close()
            assert not worker.connected((r, w))
        else:
            with pytest.raises(RuntimeError, match="warm-up"):
                await worker.warm_ping(r, w)
        assert sent == [b"*1\r\n$4\r\nPING\r\n"]
        r.feed_eof()
        assert not worker.connected((r, Writer(sent.append)))

    asyncio.run(play())


@pytest.mark.parametrize("issue", [None, "wrong_relay", "wrong_direct", "late_write"])
def test_two_ping_routes_write_before_sent_and_time_replies_independently(
    monkeypatch, capsys, issue
):
    async def play():
        t = worker.Trial(3, "a" * 32)
        stdin, shared, direct = (asyncio.StreamReader() for _ in range(3))
        skew = 5_000_000 if issue == "late_write" else 70_000
        times = iter(
            [
                10_000_000,
                300_000_000,
                300_000_000,
                300_030_000,
                300_000_000 + skew,
                308_000_000,
                560_000_000,
                570_000_000,
            ]
        )
        monkeypatch.setattr(worker, "clock", lambda: next(times))
        messages = []

        def write_direct(data):
            assert capsys.readouterr().out == "ARM 3\n"
            assert not t.release.is_set()
            messages.append(data)

        assert t.inspect(1, True, t.command, 0)
        t.gate.set_result((Writer(messages.append), t.command))
        stdin.feed_data(b"OK 3\n")
        control = asyncio.create_task(
            t.control(
                stdin, shared, Writer(messages.append), (direct, Writer(write_direct))
            )
        )
        await t.release.wait()
        assert capsys.readouterr().out == "SENT 3\n"
        echo = b"$33\r\nq" + b"a" * 32 + b"\r\n"
        assert messages == [t.command, worker.PING + t.echo, worker.PING + echo]
        direct.feed_data(t.echo if issue == "wrong_direct" else echo)
        while not hasattr(t, "bypass_pong"):
            await asyncio.sleep(0)
        assert not control.done()
        shared.feed_data(echo if issue == "wrong_relay" else t.echo)
        while not hasattr(t, "pong"):
            await asyncio.sleep(0)
        t.inspect(1, False, worker.NULLS, 561_000_000)
        stdin.feed_data(b"DONE 3\n")
        await control
        row = t.result()
        assert row["clean"] == (issue is None)
        assert row["ping_ms"] == 259.97 and row["skew_ms"] == 0.03
        assert row["bypass_ms"] == (8_000_000 - skew) / 1e6
        assert row["bypass_skew_ms"] == skew / 1e6
        assert row["round_ms"] == 261.0

    asyncio.run(asyncio.wait_for(play(), 2))
