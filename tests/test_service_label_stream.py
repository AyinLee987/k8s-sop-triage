"""Two independent turns, optional label output and a budgeted additional read."""

import json
from copy import deepcopy

import pytest
import service_label_replay as replay
from test_cart_stream import _ARGS
from test_decision_correction import _feed

from scripts import service_label_dispatch as trial
from triage import service_label_stream as stream


def _start(name, enabled):
    initial = trial.lab._fixture(name, "aligned")
    prefix = replay.actions.task.cases._history(name, initial, False)[:3]
    actor = stream.ServiceLabelStream([], enabled=enabled, **_ARGS)
    assert _feed(actor, [], prefix[0]) == (False, prefix[0])
    return prefix, actor


def _read(name, mode, enabled):
    _, pages = trial.paged._inputs(name, mode)
    slices = [s for page in pages for s in page]
    prefix, actor = _start(name, enabled)
    changed, wire = _feed(actor, prefix, trial._batch(name, "retry", False))
    assert changed is enabled and wire == trial._batch(name, "retry", enabled)
    h, _ = replay._history([*prefix, wire], slices)
    if mode in trial.paged._TIMEOUT:
        replay.actions.task.receipts._alter(h, "error_alone")
    before = deepcopy(h)
    extra = trial._extra(name, h)
    assert before == h
    if extra:
        assert _feed(actor, h, extra) == (False, extra)
        h, _ = replay._history([*h, extra], slices)
        if mode == "timeout_difference":
            replay.actions.task.receipts._alter(h, "error_alone")
    answer = trial._answer(name, h)
    assert not _feed(actor, h, {"role": "assistant", "content": answer})[0]
    assert actor.latest["state"] == "answer" and actor.label_turn == (2 if enabled else None)
    return bool(extra), json.loads(answer)


@pytest.mark.parametrize("mode", trial._NEED)
@pytest.mark.parametrize("name", trial.paged._SERVICES)
def test_additional_read_depends_on_actual_reply_not_on_scenario_key(name, mode):
    before, a = _read(name, mode, False)
    after, b = _read(name, mode, True)
    assert before and after == (mode in ("empty", "timeout_match", "timeout_difference"))
    assert a["need"] == b["need"] == trial._NEED[mode]
    assert a["basis"]["service"] == b["basis"]["service"] == [1]
    assert a["basis"]["slice"] == ([] if a["need"] == "slice" else [4])
    assert b["basis"]["slice"] == (a["basis"]["slice"] if after else [3])


def test_first_matching_page_cannot_decide_the_recovered_read():
    name = "cartservice"
    initial, pages = trial.paged._inputs(name, "timeout_match")
    ref = initial["services"][0][0]["spec"]["ports"][0]["targetPort"]
    a, b = [page[0]["ports"][0]["port"] for page in pages]
    assert a == ref and b != ref
    for enabled in (False, True):
        more, answer = _read(name, "timeout_match", enabled)
        assert more and answer["need"] == "conflict" and answer["basis"]["slice"] == [4]


@pytest.mark.parametrize("enabled", [None, False, 1, "true", {}, []])
def test_observe_by_default_or_on_nonboolean_selection(enabled):
    name = "frontend"
    prefix, actor = _start(name, enabled)
    original = trial._batch(name, "retry", False)
    assert _feed(actor, prefix, original) == (False, original)
    assert actor.label_turn is None


@pytest.mark.parametrize("reason", ["signed", "paused", "tamper", "mutated", "failure"])
def test_no_late_fallback_when_response_or_prefix_is_ineligible(reason, monkeypatch):
    name = "cartservice"
    prefix, actor = _start(name, True)
    original = trial._batch(name, "retry", False)
    if reason == "signed":
        original["thought_signature"] = "secret"
    elif reason == "paused":
        prefix[-1]["pending_approval"] = False
    elif reason == "mutated":
        prefix[0]["content"] = "changed"
    else:
        prepare = stream.dispatch_response._prepared

        def corrupt(*args):
            if reason == "failure":
                raise ValueError("secret")
            result = prepare(*args)
            result.message.tool_calls[0].function.signature = "secret"
            return result

        monkeypatch.setattr(stream.dispatch_response, "_prepared", corrupt)
    assert not _feed(actor, prefix, original)[0] and actor.label_turn is None
    assert "secret" not in repr(vars(actor))


def test_backend_rejects_changed_request_before_attempting_any_read(monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("unexpected read")

    monkeypatch.setattr(trial.backend.paged, "_capture", fail)
    for label in ("follow", "retry"):
        with pytest.raises(ValueError):
            trial._slice(None, "cartservice", [], label, {"jq_expr": "other"}, True, False)
