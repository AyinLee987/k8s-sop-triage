"""GetCart client and two reply-only relays for an otherwise empty R424 network."""

import asyncio
import json
import os
import secrets
import time

import grpc

HOLD = 0.240
METHOD = "/hipstershop.CartService/GetCart"
FRAMES = os.environ.get("FRAMES") == "1"


class Pipe:
    def __init__(self, host, port):
        self.host = host
        self.port = port
        self.generation = 0
        self.open = set()
        self.clients = set()
        self.pending = 0
        self.wait = 0
        self.events = []
        self.timing = []
        self.errors = 0

    async def relay(self, client, writer):
        self.generation += 1
        link = self.generation
        self.open.add(link)
        self.clients.add(writer)
        sink = None
        jobs = []
        try:
            source, sink = await asyncio.open_connection(self.host, self.port)
            queue = asyncio.Queue(64)

            async def send():
                while data := await client.read(65536):
                    stamp = time.monotonic_ns()
                    self.events.append((link, "request", data, 0))
                    sink.write(data)
                    if FRAMES:
                        self.timing.append(
                            (link, "request", data, stamp, time.monotonic_ns())
                        )
                    await sink.drain()

            async def collect():
                while data := await source.read(65536):
                    self.pending += 1
                    await queue.put((time.monotonic_ns(), self.wait, data))
                await queue.put(None)

            async def send_back():
                while part := await queue.get():
                    start, wait, data = part
                    if wait:
                        await asyncio.sleep(
                            max(0, start / 1e9 + wait - time.monotonic())
                        )
                    elapsed = (time.monotonic_ns() - start) / 1e6
                    self.events.append((link, "reply", data, elapsed))
                    writer.write(data)
                    if FRAMES:
                        self.timing.append(
                            (link, "reply", data, start, time.monotonic_ns())
                        )
                    await writer.drain()
                    self.pending -= 1

            jobs = [asyncio.create_task(fn()) for fn in (send, collect, send_back)]
            await asyncio.wait([jobs[0], jobs[2]], return_when=asyncio.FIRST_COMPLETED)
        except OSError:
            self.errors += 1
        finally:
            for job in jobs:
                job.cancel()
            results = await asyncio.gather(*jobs, return_exceptions=True)
            self.errors += sum(isinstance(v, Exception) for v in results)
            writer.close()
            if sink:
                sink.close()
            self.open.discard(link)
            self.clients.discard(writer)

    def snapshot(self):
        return self.generation, sorted(self.open), self.errors

    def hold_ms(self):
        waits = [t for _, phase, _, t in self.events if phase == "reply"]
        return round(max(waits), 4) if waits else None

    def payloads(self, phase):
        out = {}
        for link, kind, data, _ in self.events:
            if phase == kind:
                out[link] = out.get(link, b"") + data
        return out


def matches(inner, key):
    """One empty basket HMGET and one null triplet on the same link."""
    tag = b"\r\nhmget\r\n$" + str(len(key)).encode() + b"\r\n" + key + b"\r\n"
    requests = inner.payloads("request")
    replies = inner.payloads("reply")
    links = [k for k, v in requests.items() if tag in v.lower()]
    if len(links) != 1:
        return False
    k = links[0]
    return (
        sum(x.lower().count(b"\r\nhmget\r\n") for x in requests.values()) == 1
        and replies.get(k, b"").count(b"*3\r\n$-1\r\n$-1\r\n$-1\r\n") == 1
    )


class CloseClients:
    """Close active upstream connections before awaiting asyncio server shutdown."""

    def __init__(self, *pipes):
        self.pipes = pipes

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        for pipe in self.pipes:
            for writer in list(pipe.clients):
                writer.close()


async def exercise(count):
    outer = Pipe("cart", 7070)
    inner = Pipe("redis", 6379)
    async with (
        await asyncio.start_server(inner.relay, "0.0.0.0", 16379),
        await asyncio.start_server(outer.relay, "127.0.0.1", 17070),
        CloseClients(outer, inner),
        grpc.aio.insecure_channel(
            "127.0.0.1:17070", options=(("grpc.enable_retries", 0),)
        ) as channel,
    ):
        get = channel.unary_unary(METHOD)
        pipes = (outer, inner)
        stamps = []

        async def one(arm, ms, seq):
            clean = all(p.pending == 0 for p in pipes)
            for p in pipes:
                p.events.clear()
            outer.wait = HOLD if arm == "A" else 0
            inner.wait = HOLD if arm == "B" else 0
            trace = secrets.token_hex(16)
            parent = "00-" + trace + "-" + secrets.token_hex(8) + "-01"
            key = ("d" + trace).encode()
            # GetCartRequest.user_id is protobuf field 1. An empty Cart encodes as b"".
            request = b"\x0a" + bytes([len(key)]) + key
            empty = False
            start = time.time_ns()
            tick = time.monotonic_ns()
            try:
                response = await get(
                    request, timeout=ms / 1000, metadata=(("traceparent", parent),)
                )
                code, empty = "OK", response == b""
            except grpc.RpcError as err:
                code = err.code().name
            elapsed = (time.monotonic_ns() - tick) / 1e6
            await asyncio.sleep(0.52)
            # A late control frame can arrive after the call has ended. Do not
            # change the treatment until both queues are empty and remain quiet.
            deadline = time.monotonic() + 2
            while True:
                if time.monotonic() >= deadline:
                    raise RuntimeError("reply queues did not drain")
                before = [len(p.events) for p in pipes]
                await asyncio.sleep(0.05)
                if not any(p.pending for p in pipes) and before == [
                    len(p.events) for p in pipes
                ]:
                    break
            drift = abs((time.time_ns() - start) - (time.monotonic_ns() - tick))
            if FRAMES:
                stamps.append([trace, tick, drift, seq])
            clean &= drift < 5_000_000 and all(not p.pending for p in pipes)
            clean &= matches(inner, key)
            clean &= (
                sum(buf.count(key) for buf in outer.payloads("request").values()) == 1
            )
            clean &= [p.snapshot() for p in pipes] == initial
            clean &= len(outer.open) == 1 and len(inner.open) >= 1
            row = {
                "seq": seq,
                "window": 1 + (seq - 1) // 16,
                "arm": arm,
                "limit_ms": ms,
                "code": code,
                "client_ms": round(elapsed, 4),
                "empty": empty,
                "clean": clean,
                "outer_ms": outer.hold_ms(),
                "inner_ms": inner.hold_ms(),
            }
            return {"row": row, "trace": trace, "start": start}

        initial = []
        await asyncio.wait_for(channel.channel_ready(), timeout=12)
        for _ in range(5):
            warm = await one("H", 3000, 0)
            if warm["row"]["empty"]:
                break
        else:
            raise RuntimeError("GetCart did not return an empty cart")
        await asyncio.sleep(1.5)
        initial = [p.snapshot() for p in pipes]
        for i in range(count):
            if any(p.pending for p in pipes):
                raise RuntimeError("pending replies after washout")
            sample = await one("HAHBBHA"[i // 16], [120, 800, 800, 120][i % 4], i + 1)
            print(json.dumps(sample), flush=True)
        if FRAMES:

            def stream(pipe):
                return sorted(
                    [
                        [link, phase, data.hex(), stamp, sent]
                        for link, phase, data, stamp, sent in pipe.timing
                    ],
                    key=lambda q: q[3],
                )

            # Only this dedicated network's generated baskets and empty cache are present.
            print(
                json.dumps(
                    {"stamps": stamps, "outer": stream(outer), "inner": stream(inner)}
                ),
                flush=True,
            )


if __name__ == "__main__":
    asyncio.run(exercise(112 if os.environ["STUDY"] == "formal" else 2))
