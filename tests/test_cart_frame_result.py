"""Synthetic resets for the two reply paths."""

import pytest

from scripts import cart_frame_audit as audit
from scripts import cart_frame_result as score
from tests.test_cart_deadline_replay import sample


def fixture():
    rows = sample()
    frames = []
    for row in rows:
        a = row["arm"] == "A"
        b = row["arm"] == "B"
        short = row["limit_ms"] == 120
        stopped = (a or b) and short
        hold = 240.0 if a else 0.0
        cache = 240.0 if b else 0.0
        body = 3.0 + cache
        f = {
            "headers": 2,
            "client_rst": 8 if stopped else None,
            "server_rst": None,
            "client_rst_ms": 120.0 if stopped else None,
            "server_rst_ms": None,
            "end_ms": body,
            "data_ms": body,
            "handed_ms": body + hold,
            "held_ms": hold,
            "cache_received_ms": 1.0,
            "cache_handed_ms": 1.0 + cache,
            "cache_held_ms": cache,
            "drift_ns": 10,
        }
        if b and short:
            f.update(headers=0, end_ms=None, data_ms=None, handed_ms=None, held_ms=None)
            row.update(outer_ms=None, logged_ms=245.0, server_ms=241.0)
        frames.append(f)
    return rows, frames


def test_reset_without_body():
    rows, frames = fixture()
    d = score.replay(rows, frames)
    assert d["advance"] and not d["old_passed"]
    assert d["groups"]["A"]["120"]["body_after_return"] == 16
    b = d["groups"]["B"]["120"]
    assert b["body"] == 0 and b["client_reset"] == {"8": 16}
    assert b["at_return"] == {"unknown": 16} and b["by_500"] == {"inner": 16}
    assert b["client_reset_before_cache_handoff"] == 16


@pytest.mark.parametrize(
    "fault",
    [
        "drift",
        "no_end",
        "bad_hold",
        "no_header",
        "no_message",
        "wrong_clock",
        "indistinct",
    ],
)
def test_fail(fault):
    rows, frames = fixture()
    if fault == "drift":
        frames[0]["drift_ns"] = 5000000
    if fault == "no_end":
        frames[48].update(client_rst=None, client_rst_ms=None)
    if fault == "bad_hold":
        frames[16].update(held_ms=15.0, handed_ms=18.0)
    if fault == "no_header":
        frames[0]["headers"] = 0
    if fault == "no_message":
        frames[16].update(data_ms=None, handed_ms=None, held_ms=None)
    if fault == "wrong_clock":
        frames[16]["handed_ms"] = 14.0
        with pytest.raises(ValueError):
            score.replay(rows, frames)
        return
    if fault == "indistinct":
        rows[16]["server_ms"] = 120.0
    assert not score.replay(rows, frames)["advance"]


def test_cache_split_reply():
    key = "d" + "a" * 32
    cmd = (
        b"*5\r\n$5\r\nHMGET\r\n$33\r\n"
        + key.encode()
        + b"\r\n$6\r\nabsexp\r\n$6\r\nsldexp\r\n$4\r\ndata\r\n"
    )
    p = [
        [1, "request", cmd.hex(), 2, 4],
        [1, "reply", audit.NULLS[:3].hex(), 6, 10],
        [1, "reply", audit.NULLS[3:].hex(), 7, 240000007],
    ]
    assert audit.read_cache(p, key, 0, 300000000)["cache_held_ms"] == 240.0
    for bad in (
        p[:-1],
        p + [[1, "reply", audit.NULLS.hex(), 9, 240000009]],
        p[:-1] + [[2, *p[-1][1:]]],
    ):
        with pytest.raises(ValueError):
            audit.read_cache(bad, key, 0, 300000000)
