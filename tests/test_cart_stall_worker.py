"""Fragmented synthetic RESP messages in memory, with no Docker or sockets."""

import asyncio

import pytest

from experiments.business import cart_stall_worker as worker


class Writer:
    def __init__(self, emit):
        self.write = emit

    async def drain(self):
        pass

    def close(self):
        pass


def test_last_fragment_waits_for_ok_and_probe_round_trip_is_separate(
    monkeypatch, capsys
):
    async def play():
        stdin, client, cache, pings = (asyncio.StreamReader() for _ in range(4))
        trial = worker.Trial(7, "a" * 32)
        proxy = worker.Cache()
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
