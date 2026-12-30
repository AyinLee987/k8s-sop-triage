"""A reconnect counts toward reported usage, never toward a correct decision."""

import pytest

from scripts import impact_split_score as s


def test_cost_and_missing_are_independent():
    log = b'{"type":"error","message":"Reconnecting"}\n{"type":"turn.completed","usage":{"input_tokens":9,"output_tokens":18,"cached_input_tokens":2}}'
    assert s.usage(log) == (1, [9, 18, 2])
    assert s.usage(b"") == (0, [0, 0, 0])


def test_pairs_require_two_actions():
    assert s.paired("missing", "keep") == "missing"
    assert s.paired("move", "keep") == "switch"
    assert s.paired("keep", "move") == "reversed"
    assert s.paired("move", "move") == "constant_move"
    with pytest.raises(ValueError):
        s.paired("unknown", "unknown")


def test_registered_pairs_and_incomplete_traces():
    obj = s.check()
    assert obj["usage"] == {"reconnects": 12, "total": [2391984, 14596, 1618944]}
    scores = obj["scores"]
    assert scores["issues"] == {"": 180, "events": 12}
    assert [len(scores["scores"][k]["both"]) for k in s.q.ARMS] == [4, 0]
    assert scores["paired"]["outcome"] == [
        {"constant_move": 8},
        {"constant_move": 4, "missing": 2, "switch": 2},
    ]
    for trials in scores["paired"].values():
        assert all(sum(t.values()) == 8 for t in trials)
