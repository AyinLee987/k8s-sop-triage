from collections import Counter
from copy import deepcopy

import pytest

from scripts import stall_concurrent as t


def test_per_block_short_and_long():
    schedule = t.host.FORMAL
    assert len(schedule) == 84
    for i in range(0, 84, 21):
        block = schedule[i : i + 21]
        assert Counter(block) == {k: 3 for k in t.host.PLAN}
        assert all(len(set(block[j : j + 3])) == 1 for j in range(0, 21, 3))


def test_control_dual_release_requires_both_confirmations():
    r = {"arm": "D", "seq": 1}
    c = {
        **r,
        "verified": {"A": 7, "B": 9},
        "ready": 19,
        "sent": 30,
        "end": 590 * t.MS,
        "release": {"A": [241 * t.MS, 280 * t.MS], "B": [521 * t.MS, 569 * t.MS]},
    }
    assert t.validate_control(r, c)
    assert not t.validate_control(r, {**c, "verified": {"B": 9}})
    bad = deepcopy(c)
    bad["release"]["A"][0] = 230 * t.MS
    assert not t.validate_control(r, bad)
    assert not t.validate_control({**r, "arm": "E"}, {**c, "arm": "E"})


def test_nested_wait_requires_its_own_signal():
    base = {
        "client_ms": 880,
        "control_ms": 300,
        "round_ms": 577,
        "health_ns": 260 * t.MS,
        "serving": True,
    }
    assert t.classify(base) == {"residual": False, "health": True, "status": False}
    assert t.classify({**base, "health_ns": 0, "round_ms": 480, "serving": False}) == {
        "residual": True,
        "health": False,
        "status": True,
    }
    with pytest.raises(ValueError):
        t.strip_health([], "")
