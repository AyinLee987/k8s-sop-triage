"""Byte-level fixtures for the local, two-stream catalog observer."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from experiments.business.recommendation_frames import Observer


def frame(kind, flags, stream, payload=b""):
    return len(payload).to_bytes(3, "big") + bytes((kind, flags)) + stream.to_bytes(4, "big") + payload


def message(body):
    return b"\x00" + len(body).to_bytes(4, "big") + body


def headers(stream):
    return frame(1, 4, stream, b"x")


def request(stream):
    return headers(stream) + frame(0, 1, stream, message(b""))


def reply(stream, body):
    return headers(stream) + frame(0, 0, stream, message(body)) + frame(1, 5, stream, b"t")


SETTINGS = frame(4, 0, 0)
OPEN = b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n" + SETTINGS
PING = frame(6, 0, 0, b"12345678")


def connected():
    o = Observer()
    o.feed("up", OPEN, 1)
    o.feed("down", SETTINGS, 1)
    return o


def test_fragmented_interleaving_and_reverse_trailers_then_reuse_same_connection():
    o = Observer()
    for byte in OPEN + headers(1) + headers(3) + frame(0, 0, 1, b"\x00\x00"):
        o.feed("up", bytes([byte]), 1)
    o.feed("down", SETTINGS + frame(4, 1, 0), 2)
    o.feed("up", frame(0, 0, 3, message(b"abc")) + frame(0, 1, 1, b"\x00" * 3), 3)
    o.feed("up", frame(0, 1, 3), 4)
    o.feed("down", headers(3) + headers(1) + frame(0, 0, 1, message(b"a" * 513)), 5)
    o.feed("down", frame(8, 0, 1, b"\x00\x00\x00\x08") + PING, 6)
    # Padded DATA is split byte by byte. The body is spread over two DATA frames.
    part = message(b"xyz")
    for byte in frame(0, 8, 3, b"\x02" + part[:3] + b"pp") + frame(0, 0, 3, part[3:]):
        o.feed("down", bytes([byte]), 7)
    o.feed("down", frame(1, 1, 3, b"tail"), 8)
    o.feed("down", frame(9, 4, 3, b"ers"), 9)
    o.feed("down", frame(1, 5, 1, b"t") + PING[:-1], 10)
    assert o.read() == {1: (3, 10, 513), 3: (4, 9, 3)}
    o.feed("down", PING[-1:], 11)
    o.feed("up", request(5) + request(7), 12)
    o.feed("down", reply(5, b"") + reply(7, b"ab"), 13)
    assert o.read() == {5: (12, 13, 0), 7: (12, 13, 2)}
    with pytest.raises(ValueError):
        o.feed("up", request(5), 14)


def test_independent_directions_can_run_in_parallel():
    o = connected()
    o.feed("up", request(1), 2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(o.feed, "down", reply(1, b"abc"), 4)
        second = pool.submit(o.feed, "up", request(3), 3)
        first.result()
        second.result()
    o.feed("down", reply(3, b"ab"), 5)
    assert o.read() == {1: (2, 4, 3), 3: (3, 5, 2)}


@pytest.mark.parametrize("payload", [
    b"", b"\x00" * 4, b"\x01" + b"\x00" * 4, message(b"a")[:-1],
    message(b"") + b"x", message(b"a") + message(b"b"),
])
@pytest.mark.parametrize("direction", ["up", "down"])
def test_require_exactly_one_uncompressed_message_per_direction(direction, payload):
    o = connected()
    if direction == "down":
        o.feed("up", request(1), 2)
    frames = headers(1) + frame(0, int(direction == "up"), 1, payload)
    if direction == "down":
        frames += frame(1, 5, 1)
    with pytest.raises(ValueError):
        o.feed(direction, frames, 3)
    with pytest.raises(ValueError):
        o.read()


@pytest.mark.parametrize(("direction", "invalid"), [
    ("up", OPEN), ("up", headers(1)), ("up", headers(2)), ("up", headers(5)),
    ("up", frame(0, 1, 1)), ("up", frame(3, 0, 1, bytes(4))),
    ("down", frame(7, 0, 0, bytes(8))), ("down", frame(9, 4, 1)),
    ("down", frame(1, 0, 1) + frame(9, 4, 3)), ("down", reply(5, b"")),
    ("down", headers(1) + frame(0, 1, 1, message(b"abc"))),
    ("down", frame(1, 5, 1)), ("down", headers(1) + frame(0, 8, 1, b"\x07")),
    ("down", frame(4, 1, 0, b"abc")), ("down", frame(6, 1, 1, bytes(8))),
])
def test_fails_closed_on_invalid_stream_or_connection(direction, invalid):
    o = connected()
    o.feed("up", request(1) + request(3), 2)
    with pytest.raises(ValueError):
        o.feed(direction, invalid, 3)
    with pytest.raises(ValueError):
        o.feed("down", reply(1, b"") + reply(3, b""), 4)


@pytest.mark.parametrize("tail", [b"", headers(3), reply(3, b"x")[:-1]])
def test_read_never_returns_partial_results(tail):
    o = connected()
    o.feed("up", request(1) + request(3), 2)
    o.feed("down", reply(1, b"x") + tail, 3)
    with pytest.raises(ValueError):
        o.read()


@pytest.mark.parametrize(("direction", "chunk", "at"), [
    ("wrong", OPEN, 1), ("up", OPEN, True), ("up", OPEN, 0), ("up", b"", 1),
    ("up", b"invalid", 1), ("down", PING, 1),
])
def test_invalid_input(direction, chunk, at):
    with pytest.raises(ValueError):
        Observer().feed(direction, chunk, at)


def test_response_cannot_precede_request_even_across_direction_threads():
    o = connected()
    o.feed("up", request(1), 15)
    with pytest.raises(ValueError):
        o.feed("down", reply(1, b"abc"), 14)
