"""Offline checks of the three read boundaries, never invoking a live model."""

from copy import deepcopy

import pytest
from test_drift_receipt_continuity import _batches

from scripts import drift_receipt_continuity as replay


def test_reverse_only_adjacent_tool_runs():
    history = [
        {"role": role, "id": i}
        for i, role in enumerate(
            [
                "user",
                "assistant",
                "tool",
                "tool",
                "assistant",
                "tool",
                "assistant",
                "tool",
                "tool",
                "tool",
                "assistant",
            ]
        )
    ]
    before = deepcopy(history)
    alt = replay._reverse_batches(history)
    assert [m["id"] for m in alt] == [0, 1, 3, 2, 4, 5, 6, 9, 8, 7, 10]
    assert before == history and replay._reverse_batches(alt) == history


def _reader(pair, reverse):
    actor, rows, _, later = _batches(terminal=True, tie=pair)
    if reverse:
        rows = replay._reverse_batches(rows)
    original = deepcopy(rows)
    archive = []
    for i, m in enumerate(original):
        m.setdefault("token_count", i + 1)
        if m["role"] == "tool":
            archive.append({"tool_call_id": m["tool_call_id"], "result": {"status": "error"}})
    reader = replay._Reader(original + later, archive)
    reader.calls = 1
    reader.observer = actor
    return reader, rows, original


@pytest.mark.parametrize("multi,reverse", [(False, False), (True, False), (True, True)])
def test_synthetic_counts_and_receipt_order_reach_next_model_boundary(multi, reverse, monkeypatch):
    reader, rows, original = _reader(multi, reverse)
    reader._count(rows)
    assert rows == original
    assert reader.cache_additions == 1 + int(multi)
    assert reader.multiple == reader.reordered_rejected == int(multi)
    assert len(reader.batches) == 1
    assert [v["issued"] for v in reader.batches[0]["first_verified"]] == ([1, 2] if multi else [1])
    monkeypatch.setattr(replay.stream.loop, "_response", lambda *args: "kept")
    assert reader._complete(messages=rows, stream=False) == "kept"


def test_replay_fails_when_observer_accepts_both_orders(monkeypatch):
    reader, rows, _ = _reader(True, True)
    original = reader._read(rows)
    monkeypatch.setattr(reader, "_read", lambda _: original)
    with pytest.raises(ValueError):
        reader._count(rows)
    assert reader.reordered_rejected == 0


def test_replay_fails_if_next_completion_disagrees(monkeypatch):
    reader, rows, _ = _reader(True, False)
    reader._count(rows)
    monkeypatch.setattr(reader, "_read", lambda _: None)
    with pytest.raises(ValueError):
        reader._complete(messages=rows, stream=False)
