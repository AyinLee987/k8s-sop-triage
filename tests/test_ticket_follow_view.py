"""R405. A template payload must not show explanations or future controls."""

import pytest

from scripts import ticket_follow_view as r


def fake():
    a = {"service": "ts-a", "dispatch": "hold", "sha": "private", "evidence": "private"}
    targets = {k: {"service": "ts-a", "fault": "mem"} for k in "abc"}
    pages = {
        k: {"eligible": True, "samples": [600, 60], "metrics": [], "unused": "private"}
        for k in targets
    }
    trace = {"trace": [], "spans": [3, 1], "eligible": False}
    return (
        targets,
        pages,
        {"a": a, "b": None, "c": a},
        {"a": {**trace, "eligible": True}, "c": trace},
        {"a": dict.fromkeys("ABDM", a)},
        {"a": {"P": a, "J": {**a, "wrong": "both"}}},
    )


def test_what_is_shown():
    args = fake()
    for i in range(3, 7):
        d = r.project(*args[:i])
        assert "private" not in r.h.encode(d)
        assert d["first"]["b"] is None
        assert (d["traces"] is None) == (i == 3)
        assert (d["second"] is None) == (i < 5)
        assert (d["audit"] is None) == (i < 6)
    assert d["audit"]["a"]["P"] == {"service": "ts-a"}


def test_no_missing_controls():
    a, b, c, d, e, f = fake()
    for x, y, z in [(None, e, f), (d, {}, None), (d, e, {})]:
        with pytest.raises(ValueError):
            r.project(a, b, c, x, y, z)
