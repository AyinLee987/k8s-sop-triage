"""Only announce current review coordinates, without replacing provider messages or the host prompt."""

from copy import deepcopy

import pytest
from test_cart_stream import _ARGS
from test_decision_observer import _inspect, _tools
from test_decision_previews import _history
from test_decision_qualification import _pending
from test_decision_scope import _scenario
from test_dispatch_budget import _quote
from test_dispatch_response import _Model

from scripts import decision_preview_controls as controls
from triage import decision_preview_observer as stream
from triage import decision_previews, dispatch_response, holmes_io


def _model(row):
    wire = {k: v for k, v in row.items() if k not in ("tool_calls", "token_count")}
    calls = [_Model(**{**c, "function": _Model(**c["function"])}) for c in row.get("tool_calls", [])]
    return _Model(**wire, tool_calls=calls or None)


def _walk(rows, scope, prompt=None, *, evidence=False):
    before = deepcopy(rows)
    first = next(i for i, item in enumerate(rows) if item["role"] == "assistant")
    observer = stream.PreviewObserver(rows[:first], **_ARGS, scope=scope, evidence=evidence)
    found = []
    for i, item in enumerate(rows):
        if item["role"] != "assistant":
            continue
        model = _model(item)
        dump = model.model_dump()
        _inspect(observer, model)
        assert not observer.alert and not observer.wording_hint_only and observer.scope_location is None
        assert observer.sample_check is None and observer.payment_check is None
        assert observer.interval_check is None
        question = prompt if not model.tool_calls else None
        tools = _tools() + [{"function": {"name": "private-unrelated-tool"}}]
        assert observer.choose(rows[:i], model, compacted=False, tools=tools, prompt=question) is model
        assert observer.latest and observer.position is None and dump == model.model_dump()
        if observer.alert:
            assert observer.alert["turn"] == observer.observed
            found.append(deepcopy(observer.alert))
        for private in ("private", "visa_electron", "tool_calls", "解释用户侧", "用户反馈："):
            assert private not in repr(vars(observer))
    assert rows == before
    note = decision_previews.inspect(rows, scope=scope, prompt=prompt, evidence=evidence)
    assert observer.scope_location == note.get("scope_location")
    assert observer.sample_check == note.get("sample_check")
    assert observer.payment_check == note.get("payment_check")
    assert observer.interval_check == note.get("interval_check")
    assert found == [note[key] for key in ("tool", "answer") if note[key]]
    assert observer.wording_hint_only is note["wording_hint_only"]
    return observer, found


@pytest.mark.parametrize("scope", decision_previews.SCOPES)
def test_earlier_tool_alert_never_consumes_final_slot(scope):
    actor, alerts = _walk(_history(), scope)
    assert len(alerts) == (1 if scope == "answer" else 2)
    assert alerts[-1]["kind"] == "punctuation"
    assert not actor.active
    stale = _model(_history()[-1])
    assert actor.choose([], stale, compacted=False, tools=None) is stale
    assert actor.alert is actor.latest is None


@pytest.mark.parametrize("scope", decision_previews.SCOPES)
def test_only_broad_scope_admits_quote(scope):
    actor, alerts = _walk(_quote(), scope)
    assert len(alerts) == int(scope == "all")
    assert actor.active


@pytest.mark.parametrize("scope", decision_previews.SCOPES)
@pytest.mark.parametrize("card", [False, True])
@pytest.mark.parametrize("mode", ["original", "changed", "missing"])
def test_prompt_is_available_for_one_answer_only(scope, card, mode):
    history, report = _scenario(card)
    question = {"original": history[0]["content"], "changed": "private", "missing": None}[mode]
    actor, alerts = _walk([*history, _pending(report, True)], scope, question)
    assert len(alerts) == int(mode == "original")
    assert actor.wording_hint_only == (mode != "original")
    if alerts:
        assert alerts[0]["kind"] == "wording"
    assert not actor.active


@pytest.mark.parametrize(
    "mode", ["paused", "truncated", "resume", "wrong", "signed", "twice", "short", "unseen"]
)
def test_bad_boundary_has_no_announcement(mode):
    args = {**_ARGS}
    if mode == "resume":
        args["iteration_offset"] = 1
    if mode == "paused":
        args["tool_decisions"] = []
    actor = stream.PreviewObserver([], **args)
    model = _Model(role="assistant", content=controls._fixture(), tool_calls=None)
    if mode == "signed":
        model.thought_signature = "private"
    if mode != "unseen":
        _inspect(actor, model, reason="length" if mode == "truncated" else "stop")
    if mode == "twice":
        _inspect(actor, model)
    if mode == "wrong":
        model.content += "private"
    assert actor.choose([], model, compacted=mode == "short", tools=None) is model
    assert not actor.active and actor.alert is actor.latest is None


@pytest.mark.parametrize("scope", [None, False, 1, "private", [], {}])
def test_bad_scope_cannot_broaden_observation(scope):
    actor = stream.PreviewObserver([], **_ARGS, scope=scope)
    assert not actor.active and actor._scope is actor.alert is None


@pytest.mark.parametrize("mode", ["snapshot", "failure"])
def test_fail_closed_on_preview_exception_or_second_serialization_change(monkeypatch, mode):
    actor = stream.PreviewObserver([], **_ARGS)
    model = _Model(role="assistant", content=controls._fixture(), tool_calls=None)
    _inspect(actor, model)
    original = dispatch_response._snapshot
    calls = []

    def altered(current):
        calls.append(1)
        snapshot = original(current)
        if len(calls) > 1:
            snapshot[0]["content"] += "private"
        return snapshot

    if mode == "snapshot":
        monkeypatch.setattr(dispatch_response, "_snapshot", altered)
    else:
        monkeypatch.setattr(decision_previews, "_answer", lambda *a: 1 / 0)
    assert actor.choose([], model, compacted=False, tools=None) is model
    assert not actor.active and actor.alert is actor.latest is None
    assert actor.observed == 1 and model.content == controls._fixture()
    assert holmes_io.diagnosis_block(model.content)[1] == "malformed"
