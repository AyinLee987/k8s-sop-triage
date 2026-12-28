"""Count two successful unary gRPC calls on one transparent HTTP/2 connection.

The socket owner must reject reconnects and verify RPC success. We never decode
HPACK, metadata or protobuf. Only frame headers and gRPC lengths survive feed().
"""

from __future__ import annotations

from dataclasses import dataclass, field
from threading import Lock

_PREFACE = b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n"
_DATA, _HEADERS, _CONTINUATION = 0, 1, 9
_END_STREAM, _END_HEADERS = 1, 4


def _require(ok):
    if not ok:
        raise ValueError("invalid or incomplete unary HTTP/2 observation")


@dataclass
class _Message:
    seen: int = 0
    length: int = 0

    def add(self, data):
        for index, byte in enumerate(data[: max(0, 5 - self.seen)], self.seen):
            if index == 0:
                _require(byte == 0)  # Compression is disabled in this fixture.
            else:
                self.length = (self.length << 8) | byte
        # The rest of this slice is opaque. Don't retain even a view of it.
        self.seen += len(data)
        _require(self.seen <= self.length + 5)

    def complete(self):
        _require(self.seen == self.length + 5)


@dataclass
class _Call:
    request: _Message = field(default_factory=_Message)
    response: _Message = field(default_factory=_Message)
    sent: int = 0
    headers: bool = False
    received: int = 0


class _Reader:
    """One parser per TCP direction, shared stream state only under Observer's lock."""

    def __init__(self, up):
        self.up = up
        self.prefix = 0 if up else len(_PREFACE)
        self.first = True
        self.last_us = 0
        self.header = bytearray()
        self.continuation = None
        self.highest = 0

    def _begin(self, calls):
        self.left = int.from_bytes(self.header[:3], "big")
        self.kind, self.flags = self.header[3:5]
        self.stream = int.from_bytes(self.header[5:], "big") & 0x7FFFFFFF
        kind, stream, size = self.kind, self.stream, self.left
        if self.first:
            _require(kind == 4 and self.flags == 0)
            self.first = False
        if self.continuation is not None:
            _require(kind == _CONTINUATION and stream == self.continuation[0])
        elif kind == _HEADERS:
            _require(stream % 2 == 1)
            self.continuation = (stream, bool(self.flags & _END_STREAM))
        elif kind == _DATA:
            _require(stream in calls)
            call = calls[stream]
            if self.up:
                _require(not call.sent)
            else:
                _require(call.headers and not call.received and not self.flags & _END_STREAM)
            self.padding = None if self.flags & 8 else 0
            _require(size or self.padding == 0)
        elif kind == 2:  # PRIORITY
            _require(stream and size == 5)
        elif kind == 4:  # SETTINGS
            _require(not stream and (size == 0 if self.flags & 1 else size % 6 == 0))
        elif kind == 6:  # PING
            _require(not stream and size == 8)
        elif kind == 8:  # WINDOW_UPDATE
            _require(size == 4)
        else:
            # Includes RST_STREAM, GOAWAY, push and unsolicited CONTINUATION.
            raise ValueError(f"unexpected HTTP/2 frame type {kind}")

    def _finish(self, calls, at_us):
        stream = self.stream
        if self.kind in (_HEADERS, _CONTINUATION) and self.flags & _END_HEADERS:
            _, closing = self.continuation
            self.continuation = None
            if self.up:
                _require(not closing and stream > self.highest and len(calls) < 2)
                self.highest = stream
                calls[stream] = _Call()
            else:
                _require(stream in calls)
                call = calls[stream]
                _require(call.sent and call.sent <= at_us and not call.received)
                if closing:
                    _require(call.headers)
                    call.response.complete()
                    call.received = at_us
                else:
                    _require(not call.headers)
                    call.headers = True
        elif self.kind == _DATA and self.flags & _END_STREAM:
            call = calls[stream]
            call.request.complete()
            call.sent = at_us
        self.header.clear()

    def feed(self, calls, data, at_us):
        _require(at_us >= self.last_us)
        self.last_us = at_us
        if self.prefix < len(_PREFACE):
            n = min(len(data), len(_PREFACE) - self.prefix)
            _require(data[:n] == _PREFACE[self.prefix : self.prefix + n])
            self.prefix += n
            data = data[n:]
        while data:
            if len(self.header) < 9:
                n = min(9 - len(self.header), len(data))
                self.header.extend(data[:n])
                data = data[n:]
                if len(self.header) < 9:
                    return
                self._begin(calls)
            if self.kind == _DATA and self.padding is None:
                if not data:
                    return
                self.padding = data[0]
                _require(self.padding < self.left)
                self.left -= 1
                data = data[1:]
            n = min(len(data), self.left)
            if self.kind == _DATA:
                call = calls[self.stream]
                message = call.request if self.up else call.response
                message.add(data[: min(n, max(0, self.left - self.padding))])
            self.left -= n
            data = data[n:]
            if not self.left:
                self._finish(calls, at_us)


class Observer:
    """One observer per connection. A failed observation invalidates the run."""

    def __init__(self):
        self._lock = Lock()
        self._readers = {"up": _Reader(True), "down": _Reader(False)}
        self._calls = {}
        self._failed = False

    def feed(self, direction: str, chunk: bytes, at_us: int) -> None:
        with self._lock:
            _require(not self._failed)
            self._failed = True
            _require(direction in ("up", "down") and type(at_us) is int and at_us > 0)
            _require(isinstance(chunk, (bytes, bytearray, memoryview)) and chunk)
            self._readers[direction].feed(self._calls, memoryview(chunk).cast("B"), at_us)
            self._failed = False

    def read(self) -> dict[int, tuple[int, int, int]]:
        """Return request end, response trailers end (microseconds), response message bytes."""
        with self._lock:
            _require(not self._failed)
            self._failed = True
            _require(len(self._calls) == 2 and all(c.received for c in self._calls.values()))
            for reader in self._readers.values():
                _require(reader.continuation is None)
                # Control frames may straddle a batch boundary.
                _require(not reader.header or len(reader.header) >= 4 and reader.header[3] in (2, 4, 6, 8))
            result = {
                key: (call.sent, call.received, call.response.length)
                for key, call in self._calls.items()
            }
            self._calls.clear()
            self._failed = False
            return result
