"""R447. One serial Health/Check channel with a dedicated local TCP forwarder."""

import asyncio
import secrets
from contextlib import asynccontextmanager
from time import monotonic_ns as clock

METHOD = "/grpc.health.v1.Health/Check"
PREFACE = b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n"


def serving(reply):
    # HealthCheckResponse has one enum field. Proto3 omits the default UNKNOWN.
    if reply == b"":
        return False
    if len(reply) != 2 or reply[0] != 8 or reply[1] > 3:
        raise ValueError("invalid HealthCheckResponse")
    return reply[1] == 1


class Probe:
    def __init__(self, pipe, grpc):
        self.pipe, self.grpc = pipe, grpc
        self.buffer = bytearray()
        self.preface = True
        self.stream = -1
        self.written = None
        self.task = None

    def stable(self):
        return self.pipe.snapshot() == (1, [1], 0) and self.pipe.pending == 0

    def append(self, event):
        """Pipe.timing hook, called *after* each upstream socket write."""
        link, direction, data, _, stamp = event
        if link != 1:
            raise RuntimeError("Health connection changed")
        if direction != "request":
            return
        buf = self.buffer
        buf.extend(data)
        if self.preface:
            if len(buf) < len(PREFACE):
                return
            if not buf.startswith(PREFACE):
                raise RuntimeError("missing Health HTTP/2 preface")
            del buf[: len(PREFACE)]
            self.preface = False
        while len(buf) >= 9:
            end = 9 + int.from_bytes(buf[:3], "big")
            if len(buf) < end:
                return
            kind, flags = buf[3], buf[4]
            stream = int.from_bytes(buf[5:9], "big") & 0x7FFFFFFF
            body = buf[9:end]
            del buf[:end]
            if kind not in (0, 1):  # No clock trigger on PING, SETTINGS, etc.
                continue
            if not self.written or self.written.done() or stream != self.stream:
                raise RuntimeError("unexpected Health stream or retry")
            if kind == 1:  # One HEADERS per request, followed by unary DATA.
                if self.body is not None or flags & 1:
                    raise RuntimeError("unexpected Health HEADERS")
                self.body = bytearray()
                continue
            if self.body is None or (flags & 8 and (not body or body[0] >= len(body))):
                raise RuntimeError("invalid Health DATA")
            self.body.extend(body[1 : len(body) - body[0]] if flags & 8 else body)
            if flags & 1:
                if self.body != bytes(5):  # Uncompressed, zero-length gRPC message.
                    raise RuntimeError("expected empty Health request")
                self.written.set_result(stamp)

    async def response(self, sent):
        trace = secrets.token_hex(16)
        parent = "00-" + trace + "-" + secrets.token_hex(8) + "-01"
        try:
            reply = await self.check(
                b"", timeout=3, metadata=(("traceparent", parent),)
            )
            end = clock()
            code, ready = "OK", serving(reply)
        except self.grpc.RpcError as exc:
            end = clock()
            code, ready = exc.code().name, False
        if not self.written.done():
            raise RuntimeError("Health ended before a complete request was forwarded")
        start = self.written.result()
        return {
            "trace": trace,
            "sent_ns": start - sent,
            "elapsed_ns": end - start,
            "code": code,
            "serving": ready,
        }

    async def start(self, sent):
        """Wait for actual forwarding only, never for the server to unfreeze."""
        if self.task is not None and not self.task.done():
            raise RuntimeError("concurrent Health calls")
        self.stream += 2
        self.body = None
        self.written = asyncio.get_running_loop().create_future()
        self.task = asyncio.create_task(self.response(sent))
        await asyncio.wait(
            (self.written, self.task), return_when=asyncio.FIRST_COMPLETED
        )
        if not self.written.done():
            self.task.result()  # Propagate failure instead of notifying the host.
        return self.task


@asynccontextmanager
async def opened(base):
    if not base.FRAMES:
        raise RuntimeError("Health forwarding requires FRAMES=1")
    pipe = base.Pipe("cart", 7070)
    pipe.timing = probe = Probe(pipe, base.grpc)
    async with (
        await asyncio.start_server(pipe.relay, "127.0.0.1", 17071),
        base.CloseClients(pipe),
        base.grpc.aio.insecure_channel(
            "127.0.0.1:17071", options=(("grpc.enable_retries", 0),)
        ) as channel,
    ):
        try:
            await asyncio.wait_for(channel.channel_ready(), 12)
            probe.check = channel.unary_unary(METHOD)
            warm = await probe.start(clock())
            if (await warm)["code"] != "OK" or not probe.stable():
                raise RuntimeError("Health warm-up failed")
            yield probe
        finally:
            if probe.task is not None:
                probe.task.cancel()
                await asyncio.gather(probe.task, return_exceptions=True)
