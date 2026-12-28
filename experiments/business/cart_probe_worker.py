"""In-pod negative control. Only loopback; only GetCart for generated empty baskets."""

from __future__ import annotations

import asyncio
import itertools
import json
import re
import time

LOOPBACK = "127.0.0.1"
SERVE = 16379
BACKEND = 6379
CONNECTIONS = itertools.count(1)
EVENTS = []
DELAY = 0.0


def observations(events, user):
    """Accept a hash request for this key and an empty array reply on that connection."""
    hits = []
    extra = 0
    pattern = rb"\r\nhmget\r\n\$\d+\r\n" + re.escape(user.encode()) + rb"\r\n"
    for link in sorted({x[0] for x in events}):
        parts = [x for x in events if x[0] == link]
        out = b"".join(x[2] for x in parts if x[1] == "out")
        count = len(re.findall(pattern, out, re.IGNORECASE))
        incoming = [x for x in parts if x[1] == "back"]
        replies = b"".join(x[2] for x in incoming)
        empty = re.findall(rb"\*3\r\n(?:\$-1\r\n){3}", replies)
        if count and empty:
            hits.append((link, count, len(empty), max(x[3] for x in incoming)))
            extra += max(0, len(parts) - 2)
        else:
            extra += len(parts)
    if len(hits) != 1:
        return 0, 0, 0, 0.0, len(events)
    return *hits[0], extra


async def relay(client, writer):
    link = next(CONNECTIONS)
    try:
        source, sink = await asyncio.open_connection(LOOPBACK, BACKEND)
    except OSError:
        writer.close()
        return
    queue = asyncio.Queue(32)

    async def send():
        while data := await client.read(8192):
            EVENTS.append((link, "out", data, 0))
            sink.write(data)
            await sink.drain()

    async def receive():
        while data := await source.read(8192):
            await queue.put((time.monotonic(), DELAY, data))
        await queue.put(None)

    async def release():
        while item := await queue.get():
            arrived, delay, data = item
            await asyncio.sleep(max(0, arrived + delay - time.monotonic()))
            held = round((time.monotonic() - arrived) * 1000, 3)
            EVENTS.append((link, "back", data, held))
            writer.write(data)
            await writer.drain()

    jobs = [asyncio.create_task(fn()) for fn in (send, receive, release)]
    try:
        await asyncio.wait((jobs[0], jobs[2]), return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in jobs:
            t.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        writer.close()
        sink.close()


async def exercise():
    # Supplied by the study's existing Python recommendation image.
    import demo_pb2
    import grpc

    global DELAY
    async with grpc.aio.insecure_channel(
        "127.0.0.1:7070", options=(("grpc.enable_retries", 0),)
    ) as channel:
        get = channel.unary_unary(
            "/hipstershop.CartService/GetCart",
            request_serializer=demo_pb2.GetCartRequest.SerializeToString,
            response_deserializer=demo_pb2.Cart.FromString,
        )

        async def one(name):
            EVENTS.clear()
            start = time.monotonic()
            ok = empty = False
            try:
                cart = await get(
                    demo_pb2.GetCartRequest(user_id=name),
                    timeout=1.6,
                    wait_for_ready=True,
                )
                ok = True
                empty = not cart.user_id and not cart.items
            except grpc.RpcError:
                pass
            elapsed = round((time.monotonic() - start) * 1000, 3)
            links, reads, replies, held, extra = observations(EVENTS, name)
            return {
                "ok": ok,
                "empty": empty,
                "elapsed_ms": elapsed,
                "reads": reads,
                "replies": replies,
                "wait_ms": held,
                "extra": extra,
                "links": links,
            }

        for _ in range(20):
            row = await one("warmup-51")
            if row["ok"] and row["empty"]:
                break
            await asyncio.sleep(0.8)
        else:
            raise RuntimeError("GetCart warm-up failed")
        # Keep startup and health-check initialization out of the observation windows.
        await asyncio.sleep(20)
        zero = time.monotonic()
        for i in range(150):
            await asyncio.sleep(max(0, zero + 2 * i - time.monotonic()))
            DELAY = 0.180 if 50 <= i < 100 else 0
            start_ms = round((time.monotonic() - zero) * 1000, 3)
            row = await one(f"basket51-{i:04d}")
            print(
                json.dumps(
                    {"i": i, "start_ms": start_ms, **row}, separators=(",", ":")
                ),
                flush=True,
            )
        # Leave the reader time to collect and verify the final call set.
        await asyncio.sleep(50)


async def main():
    async with await asyncio.start_server(relay, LOOPBACK, SERVE):
        await exercise()


if __name__ == "__main__":
    asyncio.run(main())
