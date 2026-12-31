"""Synthetic monotonic time and in-memory RESP streams only."""

import asyncio
import sys
from random import Random
from types import SimpleNamespace

import pytest

from experiments.business import cart_stall_worker as worker
from experiments.business import stall_probes as p


@pytest.fixture
def sim(monkeypatch):
    state = SimpleNamespace(now=0, sent=[], readers=[])

    async def connect(*args):
        reader = asyncio.StreamReader()
        state.readers.append(reader)

        def send(data):
            assert data.startswith(b"*2\r\n$4\r\nPING\r\n")
            state.sent.append(data.split(b"\r\n")[-2])

        return reader, SimpleNamespace(write=send, close=lambda: None)

    def schedule(ticker):
        ticker.timer = SimpleNamespace(cancel=lambda: None)

    monkeypatch.setattr(asyncio, "open_connection", connect)
    monkeypatch.setattr(worker, "clock", lambda: state.now)
    monkeypatch.setattr(p, "clock", lambda: state.now)
    monkeypatch.setattr(p.Ticker, "schedule", schedule)
    return state


def test_busy_slot_late_callback_no_catchup_and_drain(sim):
    async def play():
        h = p.History("HABH")
        await h.open()
        h.start(1)
        u, v = h.tickers
        first, slow = h.phases
        assert first < slow
        period = p.PERIODS[0]
        sim.now = first - 1
        u.tick()
        assert not u.rows
        sim.now = first + 10
        u.tick()
        sim.now = first + period
        u.tick()
        sim.now = first + 2 * period + 5
        sim.readers[0].feed_data(b"$2\r\nu1\r\n")
        await asyncio.sleep(0)
        u.tick()
        assert u.rows == [
            [first, first + 10, sim.now],
            [first + period, None, None],
            [first + 2 * period, None, None],
        ]
        # A delayed timer sends only for the current slot.
        sim.now = max(first + 5 * period, slow)
        u.tick()
        v.tick()
        assert [row[1] for row in u.rows[3:-1]] == [None] * (len(u.rows) - 4)
        assert sim.sent == [b"u1", b"u2", b"v1"]
        sim.now += 1
        stop = sim.now
        sample = {}
        finishing = asyncio.create_task(h.finish(1, sample))
        await asyncio.sleep(0)
        assert not finishing.done()
        sim.now += period
        sim.readers[0].feed_data(b"$2\r\nu2\r\n")
        sim.readers[1].feed_data(b"$2\r\nv1\r\n")
        await finishing
        data = sample["periodic"]
        assert data["stop"] == stop
        assert data["100"][-1][2] == sim.now
        assert data["1000"] == [[slow, stop - 1, sim.now]]
        assert [r[0] for r in data["100"]] == list(range(first, stop, period))
        h.close()

    asyncio.run(play())


@pytest.mark.parametrize("arms,size", [("HABH", 1), ("HHHHAAAA", 4)])
def test_phase_order_window_boundaries_and_connection_reuse(sim, arms, size):
    async def play():
        h = p.History(arms)
        await h.open()
        rng = Random(202701441)
        for seq in range(1, len(arms) + 1):
            h.start(seq)
            if (seq - 1) % size == 0:
                origin = sim.now
                phases = [rng.randrange(t) for t in p.PERIODS]
            sim.readers[2].feed_data(b"$2\r\nw%d\r\n" % seq)
            record = await h.record(seq, sim.now, sim.now, sim.now)
            assert record["window"] == (seq - 1) // size + 1
            sim.now += 1
            await h.finish(seq, record)
            if seq % size:
                assert "periodic" not in record
            else:
                assert record["periodic"] == {
                    "origin": origin,
                    "stop": sim.now,
                    "phases": phases,
                    "100": [],
                    "1000": [],
                }
        assert len(sim.readers) == 3
        assert sim.sent == [b"w%d" % n for n in range(1, len(arms) + 1)]
        h.close()

    asyncio.run(play())


def test_post_response_before_done_late_echo_not_in_client_time(sim, monkeypatch):
    monkeypatch.setitem(sys.modules, "grpc", SimpleNamespace())

    async def play():
        h = p.History("HABH")
        await h.open()
        trial = worker.Trial(1, "a" * 32)

        async def get(*args, **kwargs):
            trial.gate.set_result(None)
            trial.sent = 300_000_000
            sim.now = 310_000_000
            return b""

        task = asyncio.create_task(worker.request(get, "a" * 32, trial, h))
        await asyncio.sleep(0)
        assert sim.sent == [b"w1"] and not task.done()
        sim.now = 910_000_000
        sim.readers[2].feed_data(b"$2\r\nw1\r\n")
        assert (await task)[1:] == (0, 310.0, "OK", True)
        assert trial.history == {
            "window": 1,
            "call": 0,
            "sent": 300_000_000,
            "end": 310_000_000,
            "after": [310_000_000, 910_000_000],
        }
        sim.readers[2].feed_data(b"$2\r\nw1\r\n")
        with pytest.raises(RuntimeError, match="wrong PING echo"):
            await h.record(2, 0, 0, 0)
        h.close()

    asyncio.run(play())
