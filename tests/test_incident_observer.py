"""A terminal side review has no authority to change the actual Holmes turn."""

from copy import deepcopy
from types import SimpleNamespace as Box

import pytest
from test_cart_stream import _ARGS
from test_decision_observer import _inspect, _tools
from test_decision_preview_observer import _model
from test_incident_revision import _fixture, _options, _pending, _split

from scripts import incident_stream_replay as replay
from triage import dispatch_response, incident_observer, incident_revision


def _finish(*, reason=None, compacted=False, skip=False, **options):
    history, report = _fixture()
    model = _model(_pending(report, True))
    guard = incident_observer.IncidentObserver(history[:1], **{**_ARGS, **options})
    first = _model(history[1])
    _inspect(guard, first)
    assert guard.choose(history[:1], first, compacted=False, tools=_tools()) is first
    assert not guard.packet(history[:1], first, **_options(history))
    before = deepcopy(history), model.model_dump()
    if not skip:
        _inspect(guard, model, reason=reason)
    assert guard.choose(history, model, compacted=compacted, tools=None) is model
    assert before == (history, model.model_dump())
    return guard, history, model, _options(history)


def test_one_review_for_one_verified_final_preserves_original_message_and_tools():
    guard, h, model, opts = _finish()
    before = deepcopy(h), model.model_dump()
    packet = guard.packet(h, model, **opts)
    assert packet and packet == incident_revision.prepare(
        h, dispatch_response._snapshot(model)[0], **opts
    )
    assert guard.observed == 2 and guard.latest["state"] == "answer"
    assert not guard.active and guard.position is None
    assert all(
        s not in repr(vars(guard)) for s in ("private-req", "visa_electron", "首页查询")
    )
    packet["secondary"].clear()
    packet2 = guard.packet(h, model, **opts)
    decision = _split(packet2)
    proposal = guard.proposal(h, model, decision, **opts)
    assert proposal.separated == packet2["secondary"]
    assert proposal.summary["preserved_primary"] == 1
    assert not guard.packet(h, model, **opts)
    assert not guard.proposal(h, model, decision, **opts)
    assert before == (h, model.model_dump())


@pytest.mark.parametrize(
    "options",
    [
        {"reason": "length"},
        {"skip": True},
        {"compacted": True},
        {"iteration_offset": 1},
        {"tool_number_offset": 2},
        {"frontend_tool_results": []},
        {"tool_decisions": []},
    ],
)
def test_unverified_or_resumed_answer_never_opens_a_review(options):
    guard, h, model, opts = _finish(**options)
    assert not guard.packet(h, model, **opts)


@pytest.mark.parametrize(
    "fault",
    [
        "no_issue",
        "edited",
        "new_turn",
        "compacted",
        "mismatch",
        "signed",
        "choice",
        "stale",
        "prompt",
        "miss",
        "extra",
        "cache",
        "extended",
        "declined",
    ],
)
def test_mismatched_recheck_cannot_reopen_an_offer(fault):
    guard, h, model, opts = _finish()
    packet = incident_revision.prepare(h, dispatch_response._snapshot(model)[0], **opts)
    if fault != "no_issue":
        assert guard.packet(h, model, **opts) == packet
    decision = _split(packet)
    args = dict(opts)
    if fault == "edited":
        model.content += " "
    elif fault == "new_turn":
        _inspect(guard, model)
    elif fault == "compacted":
        args["compacted"] = True
    elif fault == "mismatch":
        h[-1]["content"] += " "
    elif fault == "signed":
        model.thought_signature = "opaque"
    elif fault == "choice":
        decision = None
    elif fault == "stale":
        decision["binding"] = "0" * 64
    elif fault == "prompt":
        args["prompt"] += "changed"
    elif fault == "miss":
        assert guard.packet(h, model, prompt=None, compacted=False) is None
    elif fault == "extra":
        decision["primary"] = "override"
    elif fault == "cache":
        h[0]["token_count"] = 7
    elif fault == "extended":
        h.append(model.model_dump())
    elif fault == "declined":
        decision["choice"] = "keep"
    assert not guard.proposal(h, model, decision, **args)
    _, original, fresh, opts = _finish()
    assert not guard.packet(original, fresh, **opts)
    assert not guard.proposal(original, fresh, _split(packet), **opts)


def test_order_is_read_from_receipts_even_if_starts_race():
    subject = object.__new__(replay._Replay)
    subject.order = {"b": 0, "a": 1}
    subject.reordered = 0
    with replay._Scheduled(max_workers=16) as pool:
        tasks = [pool.submit(Box, tool_call_id=k) for k in "ab"]
        assert subject._arrivals(tasks) == tasks[::-1]
        assert subject._arrivals(tasks[::-1]) == tasks[::-1]
    assert subject.reordered == 1


def test_require_local_prices_and_pinned_dependencies_before_opening_history(
    monkeypatch,
):
    monkeypatch.delenv("LITELLM_LOCAL_MODEL_COST_MAP", raising=False)
    monkeypatch.setattr(replay, "version", lambda _: "different")
    with pytest.raises(ValueError):
        replay.reproduce(None)
    monkeypatch.setenv("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    with pytest.raises(ValueError):
        replay.reproduce(None)
