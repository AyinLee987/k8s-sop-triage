"""Serial GetCart client and probes for R439, R441, R445 and R447."""

import asyncio
import json
import os
import secrets
import sys
import time
from collections import defaultdict
from contextlib import AsyncExitStack
from time import monotonic_ns as clock

NULLS = b"*3\r\n" + b"$-1\r\n" * 3
HOLD_NS = 300_000_000
PING = b"*2\r\n$4\r\nPING\r\n"


def routed(arms):
    enabled = os.environ.get("ROUTES") == "1"
    overlap = os.environ.get("OVERLAP") == "1"
    if sum((enabled, overlap, os.environ.get("HISTORY") == "1")) > 1:
        raise ValueError("ROUTES, HISTORY and OVERLAP are mutually exclusive")
    allowed = "HAaBbDE" if overlap else "HABC" if enabled else "HAB"
    if not arms or set(arms) - set(allowed):
        raise ValueError(f"expected one of {allowed} per call")
    return enabled


def connected(pair):
    reader, writer = pair
    return not reader.at_eof() and not writer.is_closing()


async def warm_ping(reader, writer):
    writer.write(b"*1\r\n$4\r\nPING\r\n")
    await writer.drain()
    if await reader.readline() != b"+PONG\r\n" or not connected((reader, writer)):
        raise RuntimeError("PING warm-up failed")


async def expect(reader, verb, seq):
    line = await reader.readline()
    token = f"{verb} {seq}".encode("ascii")
    if line not in (token + b"\n", token + b"\r\n"):
        raise RuntimeError(f"missing or out-of-order {verb} for request {seq}")
    return clock()


class Trial:
    """Join only this request's complete command and response on the same link."""

    def __init__(self, seq, trace):
        self.seq = seq
        self.key = b"d" + trace.encode("ascii")
        self.command = (
            b"*5\r\n$5\r\nHMGET\r\n$33\r\n"
            + self.key
            + b"\r\n$6\r\nabsexp\r\n$6\r\nsldexp\r\n$4\r\ndata\r\n"
        )
        self.echo = b"$33\r\np" + self.key[1:] + b"\r\n"
        self.gate = asyncio.get_running_loop().create_future()
        self.release = asyncio.Event()
        self.requests = defaultdict(bytearray)
        self.replies = defaultdict(bytearray)
        self.link = self.sent = self.received = None
        self.bypass_sent = None

    def inspect(self, link, request, data, stamp):
        if request:
            buf = self.requests[link]
            buf.extend(data)
            if not self.gate.done() and self.command in buf:
                self.link = link
                self.arrival = stamp
                return True
        else:
            buf = self.replies[link]
            buf.extend(data)
            if link == self.link and self.received is None and NULLS in buf:
                self.received = stamp
        return False

    async def control(self, stdin, ping_reader, ping_writer, bypass=None, health=None):
        writer, last = await self.gate
        print("ARM", self.seq, flush=True)
        self.ack = await expect(stdin, "OK", self.seq)
        await asyncio.sleep(max(0, self.arrival + HOLD_NS - clock()) / 1e9)
        ping = PING + self.echo
        if bypass is not None:
            direct_echo = b"$33\r\nq" + self.key[1:] + b"\r\n"
            direct_ping = PING + direct_echo
        # Local enqueue timestamps only. Write all Redis commands without yielding.
        writer.write(last)
        self.sent = clock()
        ping_writer.write(ping)
        self.ping_sent = clock()
        if bypass is not None:
            bypass[1].write(direct_ping)
            self.bypass_sent = clock()
        if health is not None:
            reply = await health.start(self.sent)
        self.release.set()
        print("SENT", self.seq, flush=True)

        async def check_ping():
            data = await ping_reader.readexactly(len(self.echo))
            self.pong = clock()
            self.echo_ok = data == self.echo

        async def check_direct():
            data = await bypass[0].readexactly(len(direct_echo))
            self.bypass_pong = clock()
            self.bypass_ok = data == direct_echo

        checks = [check_ping(), expect(stdin, "DONE", self.seq), ping_writer.drain()]
        if bypass is not None:
            checks.extend([check_direct(), bypass[1].drain()])
        if health is not None:
            checks.append(reply)
        results = await asyncio.gather(*checks)
        if health is not None:
            self.health = results[-1]

    def result(self):
        count = sum(b.upper().count(b"\r\nHMGET\r\n") for b in self.requests.values())
        clean = (
            self.echo_ok
            and self.arrival <= self.ack <= self.sent <= self.ping_sent <= self.pong
            and self.received is not None
            and self.received >= self.sent
            and count == 1
            and sum(b.count(NULLS) for b in self.replies.values()) == 1
            and 295_000_000 <= self.sent - self.arrival <= 350_000_000
        )
        row = {
            "clean": clean,
            "control_ms": (self.sent - self.arrival) / 1e6,
            "ack_ms": (self.ack - self.arrival) / 1e6,
            "round_ms": None
            if self.received is None
            else (self.received - self.sent) / 1e6,
            "ping_ms": (self.pong - self.ping_sent) / 1e6,
            "skew_ms": (self.ping_sent - self.sent) / 1e6,
        }
        if self.bypass_sent is not None:
            row["clean"] &= (
                self.bypass_ok
                and self.ping_sent <= self.bypass_sent <= self.bypass_pong
                and self.bypass_sent - self.sent < 5_000_000
            )
            row["bypass_ms"] = (self.bypass_pong - self.bypass_sent) / 1e6
            row["bypass_skew_ms"] = (self.bypass_sent - self.sent) / 1e6
        return row


class Cache:
    def __init__(self, host="redis"):
        self.host = host
        self.generation = 0
        self.clients = set()
        self.active = None

    def snapshot(self):
        return self.generation, len(self.clients)

    async def relay(self, reader, writer):
        self.generation += 1
        link = self.generation
        self.clients.add(writer)

        async def move(source, sink, request):
            while data := await source.read(65536):
                stamp = clock()
                trial = self.active
                if trial and trial.inspect(link, request, data, stamp):
                    # Only the control task writes this fragment. Keep subsequent
                    # bytes behind it while Redis can still return earlier replies.
                    trial.gate.set_result((sink, data))
                    await trial.release.wait()
                else:
                    sink.write(data)
                await sink.drain()

        tasks = []
        target = None
        try:
            source, target = await asyncio.open_connection(self.host, 6379)
            tasks.append(asyncio.create_task(move(reader, target, True)))
            tasks.append(asyncio.create_task(move(source, writer, False)))
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            self.clients.discard(writer)
            writer.close()
            if target:
                target.close()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


async def request(get, trace, trial=None, history=None):
    import grpc

    key = b"d" + trace.encode("ascii")
    body = b"\x0a" + bytes([len(key)]) + key
    parent = "00-" + trace + "-" + secrets.token_hex(8) + "-01"
    start, tick = time.time_ns(), clock()
    try:
        reply = await get(body, timeout=3, metadata=(("traceparent", parent),))
        code, empty = "OK", reply == b""
    except grpc.RpcError as exc:
        code, empty = exc.code().name, False
    end = clock()
    elapsed = (end - tick) / 1e6
    if trial and not trial.gate.done():
        raise RuntimeError(f"GetCart {trial.seq} ended without a matching HMGET")
    if history is not None:
        # Do not wait for the host's DONE before probing the returned call.
        trial.history = await history.record(trial.seq, trial.sent, tick, end)
    return start, tick, elapsed, code, empty


async def exercise(arms, stdin):
    routes = routed(arms)
    import cart_deadline_worker as base

    outer, inner = base.Pipe("cart", 7070), Cache("relay" if routes else "redis")
    async with (
        await asyncio.start_server(inner.relay, "0.0.0.0", 16379),
        await asyncio.start_server(outer.relay, "127.0.0.1", 17070),
        base.CloseClients(outer, inner),
        base.grpc.aio.insecure_channel(
            "127.0.0.1:17070", options=(("grpc.enable_retries", 0),)
        ) as channel,
        AsyncExitStack() as extra,
    ):
        await asyncio.wait_for(channel.channel_ready(), 12)
        get = channel.unary_unary(base.METHOD)
        for _ in range(5):
            if (await request(get, secrets.token_hex(16)))[-1]:
                break
        else:
            raise RuntimeError("GetCart warm-up failed")
        health = None
        if os.environ.get("OVERLAP") == "1":
            if __package__:
                from . import stall_health
            else:
                import stall_health
            health = await extra.enter_async_context(stall_health.opened(base))
        await asyncio.sleep(1.5)
        initial = outer.snapshot(), inner.snapshot()
        ping = await asyncio.open_connection(inner.host, 6379)
        bypass = None
        link = None
        history = None
        try:
            if routes:
                bypass = await asyncio.open_connection("redis", 6379)
                await asyncio.wait_for(
                    asyncio.gather(warm_ping(*ping), warm_ping(*bypass)), 6
                )
            elif os.environ.get("HISTORY") == "1":
                if __package__:
                    from .stall_probes import History
                else:
                    from stall_probes import History
                history = History(arms)
                await history.open()
            for seq, arm in enumerate(arms, 1):
                outer.events.clear()
                trace = secrets.token_hex(16)
                inner.active = trial = Trial(seq, trace)
                if history is not None:
                    history.start(seq)
                call, _ = await asyncio.wait_for(
                    asyncio.gather(
                        request(get, trace, trial, history),
                        trial.control(stdin, *ping, bypass, health),
                    ),
                    6,
                )
                start, tick, elapsed, code, empty = call
                await asyncio.sleep(max(0.055, 0.54 - (clock() - tick) / 1e9))
                drift = abs((time.time_ns() - start) - (clock() - tick))
                if link is None:
                    link = trial.link
                row = trial.result()
                row.update(
                    seq=seq,
                    arm=arm,
                    limit_ms=3000,
                    code=code,
                    client_ms=elapsed,
                    empty=empty,
                    drift_ns=drift,
                )
                row["clean"] &= (
                    drift < 5_000_000
                    and code == "OK"
                    and empty
                    and trial.link == link
                    and initial == (outer.snapshot(), inner.snapshot())
                    and len(outer.open) == 1
                    and outer.pending == 0
                    and bool(inner.clients)
                    and sum(
                        buf.count(trial.key)
                        for buf in outer.payloads("request").values()
                    )
                    == 1
                    and connected(ping)
                    and (bypass is None or connected(bypass))
                )
                inner.active = None
                sample = {"trace": trace, "start": start, "row": row}
                if health is not None:
                    sample["health"] = trial.health
                    row["clean"] &= (
                        health.stable()
                        and trial.ping_sent - trial.sent
                        <= trial.health["sent_ns"]
                        < 5_000_000
                        and trial.health["elapsed_ns"] >= 0
                        and trial.health["trace"] != trace
                    )
                if history is not None:
                    await history.finish(seq, trial.history)
                    sample["history"] = trial.history
                print("ROW " + json.dumps(sample), flush=True)
        finally:
            if history is not None:
                history.close()
            if bypass is not None:
                bypass[1].close()
            ping[1].close()


async def main():
    arms = os.environ["ARMS"]
    routed(arms)
    reader = asyncio.StreamReader()
    transport, _ = await asyncio.get_running_loop().connect_read_pipe(
        lambda: asyncio.StreamReaderProtocol(reader), sys.stdin.buffer
    )
    try:
        await exercise(arms, reader)
    finally:
        transport.close()


if __name__ == "__main__":
    asyncio.run(main())
