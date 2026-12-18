"""Pre-dispatch checks remain isolated from earlier findings, replies and tool edits."""

from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_cart_stream import _ARGS
from test_decision_observer import _choose, _inspect, _tools
from test_decision_preview_observer import _model
from test_drift_windows_cli import _retry

from scripts import drift_stream_replay as replay
from triage import decision_drift, log_precision
from triage.decision_drift_observer import DriftObserver


def _check():
    return {
        "upstream_sha": log_precision.SHA,
        "alternative": "fixed-ms-v1",
        "checks": [{"turn": 1, "issued": 1, "requested_ms": [500, 830], "effective_ms": [0, 0]}],
    }


@pytest.mark.parametrize("enabled", [True, False, None, 1, "true"])
def test_current_choice_only_no_carryover_or_retroactive_first(enabled):
    h = _retry()
    before = deepcopy(h)
    actor = DriftObserver([], **_ARGS, compare_windows=enabled)
    for i in (0, 2, 4):
        model = _model(h[i])
        _inspect(actor, model)
        assert actor.current is None
        _choose(actor, h[:i], model, tools=_tools())
        actual = actor.current
        assert actual and actual == decision_drift.pending(
            h[: i + 1], compacted=False, compare_windows=enabled
        )
        expected = _check() if enabled is True and not i else None
        assert actual.get("window_comparison") == expected
        assert not actor.first_action and not actor.first
        assert {k: v for k, v in actual.items() if k != "window_comparison"} == decision_drift.pending(
            h[: i + 1], compacted=False
        )
        if expected:
            actual["window_comparison"]["checks"][0]["issued"] = 999
    assert h == before


def test_mixed_parallel_batch_uses_exact_folded_order():
    h = _retry()
    calls = h[0]["tool_calls"] + h[2]["tool_calls"]
    actor = DriftObserver([], **_ARGS, compare_windows=True)

    def message(batch):
        return _model({"role": "assistant", "tool_calls": batch})

    _inspect(actor, message([calls[1]]), message([calls[0]]))
    _choose(actor, [], message(calls[::-1]), tools=_tools())
    expected = _check()
    expected["checks"][0]["issued"] = 2
    assert actor.current["window_comparison"] == expected


@pytest.mark.parametrize("bad", ["changed", "absent", "compaction", "truncated", "no_tools"])
def test_choice_and_compaction_guards_cover_time_comparison(bad):
    actor = DriftObserver([], **_ARGS, compare_windows=True)
    h = _retry()
    first = _model(h[0])
    if bad != "absent":
        _inspect(actor, first, reason="length" if bad == "truncated" else None)
    _choose(
        actor,
        [],
        _model(h[2]) if bad == "changed" else first,
        tools=[] if bad == "no_tools" else _tools(),
        compacted=bad == "compaction",
    )
    assert actor.current is None and not actor.active and not actor.first_action


def test_replay_rejects_future_page_before_issuing_any_call():
    h = _retry()
    archive = [
        {"tool_call_id": m["tool_call_id"], "result": {"status": "no_data"}} for m in h if m["role"] == "tool"
    ]
    runner = replay._WindowReplay(h, archive)
    early = _check()
    early["checks"][0]["page"] = {"visible_from": 2}
    runner.calls = 1
    runner.observer = SimpleNamespace(observed=1, current={"turn": 1, "window_comparison": early})
    with pytest.raises(ValueError):
        runner._invoke(tool_to_call=SimpleNamespace(id=h[0]["tool_calls"][0]["id"]))
    assert not runner.visited
    with pytest.raises(ValueError):
        runner.verified()
