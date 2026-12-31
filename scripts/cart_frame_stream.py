"""R425. Offline HTTP/2 frame accounting for this fixture's single GetCart channel.

The request body carries the key. Header blocks stay opaque. Receive and write
times belong to relay chunks; a write is not confirmation of client delivery.
"""

import re
from bisect import bisect_right

PREFACE = b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n"
DATA, HEADERS, RST, SETTINGS, CONTINUATION = 0, 1, 3, 4, 9
END_STREAM, END_HEADERS, PADDED, PRIORITY = 1, 4, 8, 32


def _need(ok, message):
    if not ok:
        raise ValueError(message)


def _directions(parts):
    _need(isinstance(parts, list) and parts, "empty recording")
    chunks = {"request": [], "reply": []}
    link = None
    for part in parts:
        _need(isinstance(part, (tuple, list)) and len(part) == 5, "bad part")
        connection, phase, text, received, written = part
        _need(type(connection) is int and link in (None, connection), "changed link")
        link = connection
        _need(phase in ("request", "reply"), "bad direction")
        _need(type(text) is str and re.fullmatch("[0-9A-Fa-f]+", text), "bad bytes")
        items = chunks[phase]
        _need(
            type(received) is int
            and type(written) is int
            and 0 <= received <= written
            and (not items or (items[-1][1] <= received and items[-1][2] <= written)),
            "invalid relay clock",
        )
        items.append((bytes.fromhex(text), received, written))
    return chunks


def _frames(chunks, up):
    """Return the clocks of the frame edges and of the last unpadded payload byte."""
    buf = bytearray()
    ends = []
    for chunk, _, _ in chunks:
        buf.extend(chunk)
        ends.append(len(buf))

    def stamp(i):
        return chunks[bisect_right(ends, i)][1:]

    pos = len(PREFACE) if up else 0
    _need(not up or buf.startswith(PREFACE), "bad HTTP/2 preface")
    initial = True
    continuation = None
    while pos < len(buf):
        _need(pos + 9 <= len(buf), "partial frame header")
        start = pos
        size = int.from_bytes(buf[pos : pos + 3], "big")
        kind, flags = buf[pos + 3 : pos + 5]
        stream = int.from_bytes(buf[pos + 5 : pos + 9], "big") & 0x7FFFFFFF
        left = pos + 9
        pos = right = left + size
        _need(pos <= len(buf), "partial frame payload")
        if initial:
            _need(kind == SETTINGS and not flags & 1, "missing initial settings")
            initial = False
        if continuation is not None:
            _need(
                kind == CONTINUATION and stream == continuation, "broken header block"
            )
        else:
            _need(kind != CONTINUATION, "orphan continuation")
        if kind in (HEADERS, CONTINUATION):
            continuation = None if flags & END_HEADERS else stream
        if kind not in (HEADERS, DATA, RST, CONTINUATION):
            # No PUSH_PROMISE is expected on the unary client channel.
            if kind == SETTINGS:
                _need(
                    not stream and (size == 0 if flags & 1 else size % 6 == 0),
                    "bad settings",
                )
            elif kind == 6:
                _need(not stream and size == 8, "bad ping")
            elif kind == 8:
                _need(size == 4, "bad window update")
            elif kind == 2:
                _need(stream and size == 5, "bad priority")
            elif kind == 7:
                _need(not stream and size >= 8, "bad goaway")
            elif kind == 5:
                raise ValueError("unexpected server push")
            continue
        _need(stream % 2 == 1, "invalid RPC stream")
        if kind in (HEADERS, DATA) and flags & PADDED:
            _need(size > 0, "no pad length")
            right -= buf[left]
            left += 1
        if kind == HEADERS and flags & PRIORITY:
            left += 5
        _need(left <= right and (kind != RST or size == 4), "bad padding or reset")
        yield (
            stream,
            kind,
            flags,
            buf[left:right],
            stamp(start)[0],
            stamp(pos - 1),
            stamp(right - 1),
        )
    _need(not initial and continuation is None, "incomplete connection")


def _ms(ns):
    return round(ns / 1_000_000, 4)


def observe(parts, calls):
    """Bind each serial call by time, odd stream ID and its exact unary key."""
    _need(isinstance(calls, (list, tuple)) and calls, "missing calls")
    starts, keys, rows = [], set(), []
    for item in calls:
        _need(isinstance(item, (list, tuple)) and len(item) == 2, "bad call")
        key, t = item
        _need(
            type(key) is str and re.fullmatch("d[0-9a-f]{32}", key) and key not in keys,
            "bad or duplicate key",
        )
        _need(
            type(t) is int and t >= 0 and (not starts or t > starts[-1]),
            "bad call time",
        )
        starts.append(t)
        keys.add(key)
        rows.append(
            {
                "headers": 0,
                "client_rst": None,
                "server_rst": None,
                "client_rst_ms": None,
                "server_rst_ms": None,
                "end_ms": None,
                "data_ms": None,
                "handed_ms": None,
                "held_ms": None,
            }
        )

    streams = {}
    for phase, chunks in _directions(parts).items():
        up = phase == "request"
        seen, ended = set(), set()
        bodies = [bytearray() for _ in calls]
        for stream, kind, flags, payload, first, (received, written), tail in _frames(
            chunks, up
        ):
            i = bisect_right(starts, first) - 1
            _need(
                i >= 0 and bisect_right(starts, written) == i + 1, "frame crossed calls"
            )
            if up and stream not in streams:
                _need(
                    kind == HEADERS
                    and i == len(streams)
                    and stream > max(streams, default=0),
                    "unexpected request stream",
                )
                streams[stream] = i
            _need(streams.get(stream) == i, "stream outside its call")
            row, t = rows[i], starts[i]
            if kind == RST:
                # A reset in one direction can race with replies in the other.
                side = "client_rst" if up else "server_rst"
                if row[side] is None:
                    row[side] = int.from_bytes(payload, "big")
                    row[side + "_ms"] = _ms(received - t)
                continue
            if kind == CONTINUATION:
                continue
            _need(i not in ended, "frame after END_STREAM")
            if kind == HEADERS:
                seen.add(i)
                if not up:
                    row["headers"] += 1
            else:
                _need(i in seen, "DATA without HEADERS")
                bodies[i].extend(payload)
                if not up and payload and len(bodies[i]) == 5:
                    row["data_ms"] = _ms(tail[0] - t)
                    row["handed_ms"] = _ms(tail[1] - t)
                    row["held_ms"] = _ms(tail[1] - tail[0])
            if flags & END_STREAM:
                ended.add(i)
                if not up:
                    row["end_ms"] = _ms(received - t)
        for i, body in enumerate(bodies):
            if up:
                # No compression, one 35-byte protobuf, field 1 is the 33-byte key.
                expected = b"\0\0\0\0\x23\x0a\x21" + calls[i][0].encode("ascii")
                _need(
                    i in ended and body == expected, "incomplete or mismatched GetCart"
                )
            else:
                _need(not body or body == bytes(5), "unexpected or partial empty cart")
    return rows
