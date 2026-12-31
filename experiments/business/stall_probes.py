"""R441. Two independent periodic Redis probes and one post-response probe."""

import asyncio
from random import Random
from time import monotonic_ns as clock

PERIODS = (100_000_000, 1_000_000_000)


class Probe:
    def __init__(self, prefix, reader, writer):
        self.prefix, self.reader, self.writer = prefix, reader, writer
        self.count = 0

    def send(self, row):
        self.count += 1
        key = f"{self.prefix}{self.count}".encode("ascii")
        echo = b"$%d\r\n%s\r\n" % (len(key), key)
        self.writer.write(b"*2\r\n$4\r\nPING\r\n" + echo)
        row[-2] = clock()

        async def receive():
            data = await self.reader.readexactly(len(echo))
            row[-1] = clock()
            if data != echo:
                raise RuntimeError(f"wrong PING echo for {key!r}")

        return asyncio.create_task(receive())


class Ticker:
    """Keep the original schedule even when a PING spans several slots."""

    def __init__(self, probe, period, first):
        self.probe, self.period, self.due = probe, period, first
        self.rows = []
        self.pending = []
        self.last = None
        self.schedule()

    def schedule(self):
        delay = max(0, self.due - clock()) / 1e9
        self.timer = asyncio.get_running_loop().call_later(delay, self.tick)

    def tick(self):
        now = clock()
        while self.due <= now:
            slot = [self.due, None, None]
            self.rows.append(slot)
            self.due += self.period
            # Missed ticks cannot be backfilled. Use completion at the planned
            # instant, even if the callback itself ran after the reply arrived.
            if self.due <= now:
                continue
            if self.last is not None and (
                self.last[2] is None or self.last[2] > slot[0]
            ):
                continue
            self.pending.append(self.probe.send(slot))
            self.last = slot
        self.schedule()

    def stop(self, stop):
        self.timer.cancel()
        while self.due < stop:
            self.rows.append([self.due, None, None])
            self.due += self.period


class History:
    def __init__(self, arms):
        self.size = 1 if arms == "HABH" else 4
        self.rng = Random(202701441)
        self.probes = []
        self.tickers = []

    async def open(self):
        for prefix in "uvw":
            conn = await asyncio.open_connection("redis", 6379)
            self.probes.append(Probe(prefix, *conn))

    def start(self, seq):
        if (seq - 1) % self.size:
            return
        self.phases = [self.rng.randrange(p) for p in PERIODS]
        self.origin = clock()
        self.tickers = [
            Ticker(probe, period, self.origin + phase)
            for probe, period, phase in zip(self.probes, PERIODS, self.phases)
        ]

    async def record(self, seq, sent, call, end):
        after = [None, None]
        await self.probes[2].send(after)
        return {
            "window": (seq - 1) // self.size + 1,
            "sent": sent,
            "call": call,
            "end": end,
            "after": after,
        }

    async def finish(self, seq, record):
        if seq % self.size:
            return
        stop = clock()
        for ticker in self.tickers:
            ticker.stop(stop)
        await asyncio.wait_for(
            asyncio.gather(*(task for t in self.tickers for task in t.pending)), 6
        )
        record["periodic"] = {
            "origin": self.origin,
            "stop": stop,
            "phases": self.phases,
            "100": self.tickers[0].rows,
            "1000": self.tickers[1].rows,
        }
        self.tickers.clear()

    def close(self):
        for ticker in self.tickers:
            ticker.timer.cancel()
        for probe in self.probes:
            probe.writer.close()
