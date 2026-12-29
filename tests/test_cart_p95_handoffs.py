from collections import Counter

import pytest

from scripts import cart_p95_handoffs as t
from scripts import rpc_handoff_run as run


def test_visible_only_and_frozen(tmp_path):
    folder = tmp_path / "pilot"
    run.enroll(folder, t)
    rows, tickets = run.inputs(folder, t)
    assert len(rows) == 8 and len(tickets) == 16
    with pytest.raises(ValueError):
        run.inputs(folder)
    for slot, (i, first) in t.design().items():
        row = rows[i - 1]
        msg, replies = t.request(row, (i, first), tickets[slot])
        assert str(row["max_ns"]) not in msg and str(row["get_ns"]) not in msg
        for j, name in enumerate(("max_ns", "get_ns")):
            position = j if first == "max" else 1 - j
            assert str(row[name]) in replies[position]["text"]
            assert str(row[name]) not in replies[1 - position]["text"]
        assert replies[-1]["text"] == t.LAST
        assert t.ASK in t.LAST and t.old.ASK not in t.LAST


def test_witnesses_and_boundaries():
    keys = t.verify()
    assert Counter(k for line in keys for k in line) == {
        "unknown": 20,
        "yes": 9,
        "no": 19,
    }
    row = {
        "full_ns": 300_000_000,
        "post_ns": 9_000_000,
        "max_ns": t.TARGET,
        "get_ns": 275_000_000,
    }
    assert t.key(row, "max", 2) == "unknown"
    assert t.key(row, "max", 3) == "yes"
    row["max_ns"] -= 1
    assert t.key(row, "max", 2) == "no"
    with pytest.raises(ValueError):
        t.key(row, "other", 2)
