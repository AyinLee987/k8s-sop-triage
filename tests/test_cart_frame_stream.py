"""Synthetic TCP chunks only. No local captures or external calls."""

import pytest

from scripts.cart_frame_stream import observe

PREFACE = b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n"
NS = 1_000_000
T = 2_000_000_000
KEY = "d" + "a" * 32
NEXT = "d" + "b" * 32
CALLS = [(KEY, T)]
SECOND = (NEXT, T + 1000 * NS)


def frame(kind, flags=0, sid=0, data=b""):
    return (
        len(data).to_bytes(3, "big")
        + bytes((kind, flags))
        + sid.to_bytes(4, "big")
        + data
    )


def part(phase, value, ms, hold=0):
    t = T + ms * NS
    return [1, phase, value.hex(), t, t + hold * NS]


def reset(sid, error=8):
    return frame(3, 0, sid, error.to_bytes(4, "big"))


def request(sid, key):
    body = b"\x0a\x21" + key.encode()
    raw = b"\0" + len(body).to_bytes(4, "big") + body
    return (
        frame(1, 4, sid, b"h") + frame(0, 0, sid, raw[:1]) + frame(0, 1, sid, raw[1:])
    )


SETTINGS = frame(4)
PING = frame(6, 0, 0, b"abcdefgh")
OPEN = PREFACE + SETTINGS
HEAD = frame(1, 4, 1, b"x")
CART = frame(0, 0, 1, bytes(5))
TRAILER = frame(1, 5, 1, b"t")


def start():
    return [
        part("request", OPEN, -3),
        part("reply", SETTINGS, -2),
        part("request", request(1, KEY), 1),
    ]


def test_padded_message_clock_is_last_business_byte_not_padding_trailers_or_controls():
    parts = start()
    data = frame(0, 8, 1, b"\x02" + bytes(3) + b"pp")
    parts += [
        part("reply", HEAD + frame(0, 0, 1, bytes(2)) + data[:-3], 2, 240),
        part("request", reset(1), 122),
        part("reply", data[-3:-2], 3, 241),
        part("reply", data[-2:] + TRAILER, 4, 242),
        part("reply", PING, 12, 280),
    ]
    assert observe(parts, CALLS) == [
        {
            "headers": 2,
            "client_rst": 8,
            "server_rst": None,
            "client_rst_ms": 122.0,
            "server_rst_ms": None,
            "end_ms": 4.0,
            "data_ms": 3.0,
            "handed_ms": 244.0,
            "held_ms": 241.0,
        }
    ]


def test_every_byte_fragmented_including_continuation_and_reset():
    parts = []
    for direction, value, t in [
        ("request", OPEN + request(1, KEY), 1),
        ("reply", SETTINGS + frame(1, 0, 1, b"h") + frame(9, 4, 1, b"x") + CART, 3),
        ("reply", reset(1, 0), 4),
        ("request", reset(1), 8),
    ]:
        parts.extend(part(direction, bytes([byte]), t) for byte in value)
    row = observe(parts, CALLS)[0]
    assert row["headers"] == 1 and row["end_ms"] is None
    assert row["data_ms"] == 3 and row["held_ms"] == 0.0
    assert row["client_rst"] == 8 and row["server_rst"] == 0
    assert row["client_rst_ms"] == 8 and row["server_rst_ms"] == 4


def test_serial_calls_keep_resets_late_replies_and_grpc_clocks_separate():
    parts = start() + [
        part("request", reset(1), 120),
        part("reply", HEAD + CART + TRAILER, 210, 5),
        part("request", PING + request(5, NEXT), 1001),
        part("reply", reset(5, 2), 1121),
    ]
    first, second = observe(parts, [*CALLS, SECOND])
    assert first["client_rst_ms"] == 120 and first["data_ms"] == 210
    assert first["end_ms"] == 210 and first["handed_ms"] == 215
    assert second["server_rst"] == 2 and second["server_rst_ms"] == 121
    assert second["headers"] == 0 and second["data_ms"] is None


def test_controls_only_or_trailers_only_do_not_manufacture_an_empty_response():
    ctrl = PING + frame(8, 0, 1, bytes.fromhex("00000010")) + frame(4, 1)
    row = observe(start() + [part("reply", ctrl, 17, 240)], CALLS)[0]
    assert row["headers"] == 0 and all(
        v is None for k, v in row.items() if k != "headers"
    )
    row = observe(start() + [part("reply", TRAILER, 20)], CALLS)[0]
    assert row["headers"] == 1 and row["end_ms"] == 20
    assert row["data_ms"] is None and row["held_ms"] is None


def test_end_stream_data_and_fractional_times():
    block = part("reply", HEAD + frame(0, 1, 1, bytes(5)), 3, 240)
    block[3] += 123456
    block[4] += 123467
    row = observe([*start(), block], CALLS)[0]
    assert row["data_ms"] == row["end_ms"] == 3.1235
    assert row["handed_ms"] == 243.1235
    assert row["held_ms"] == 240.0


@pytest.mark.parametrize(
    "bad",
    [
        HEAD[:6],
        HEAD[:-1],
        frame(1, 0, 1, b"x"),
        frame(9, 4, 1, b"tail"),
        frame(1, 0, 1, b"a") + PING,
        frame(1, 0, 1) + frame(9, 4, 3),
        HEAD + frame(0, 8, 1, b"\x08"),
        HEAD + frame(0, 0, 1, bytes(4)),
        HEAD + CART + CART,
        HEAD + frame(0, 0, 1, b"\x01" + bytes(4)),
        CART,
        frame(1, 4, 3),
        frame(1, 4, 2),
        reset(3),
        frame(3, 0, 1, b"x"),
        frame(4, 1, 0, b"x"),
        frame(6),
        frame(8, 0, 0, b"x"),
        frame(5, 4, 1),
    ],
)
def test_broken_frames_and_unsolicited_streams(bad):
    with pytest.raises(ValueError):
        observe(start() + [part("reply", bad, 2)], CALLS)


def test_interleaved_calls_duplicate_keys_reconnect_and_incomplete_connections():
    second = part("request", request(3, NEXT), 1001)
    parts = [*start(), second]
    calls = [*CALLS, SECOND]
    for bad, items in [
        (parts + [part("reply", HEAD, 1002)], calls),
        (parts + [part("reply", HEAD, 999, 2)], calls),
        (parts, [*CALLS, (KEY, SECOND[1])]),
        (parts, [*CALLS, (NEXT, T)]),
        (parts, CALLS),
        (start(), calls),
        (start()[1:], CALLS),
        (start()[::2], CALLS),
        (start()[:2] + [part("request", request(1, NEXT), 1)], CALLS),
        (start()[:2] + [part("request", request(1, KEY)[:-1], 1)], CALLS),
        (start() + [part("request", request(3, KEY), 20)], CALLS),
        (start() + [[2, *part("reply", HEAD, 2)[1:]]], CALLS),
        (start() + [part("reply", HEAD, 2, -1)], CALLS),
    ]:
        with pytest.raises(ValueError):
            observe(bad, items)
