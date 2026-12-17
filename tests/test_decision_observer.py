"""Read the actual merged reply once, including a normal terminal response."""

from copy import deepcopy
from types import SimpleNamespace as Box

import pytest
from test_cart_burst import _group
from test_cart_claim import _msg
from test_cart_reply_guards import _page
from test_cart_request_review import messages
from test_cart_stream import _ARGS, _plain
from test_dispatch_budget import _quote
from test_dispatch_response import _Model
from test_dispatch_shadow import _tools

from triage import decision_observer, decision_review


def _new(**opts):
    return decision_observer.DecisionObserver([], **{**_ARGS, **opts})


def _inspect(actor, *models, reason=None):
    choices = [
        Box(index=i, message=m, finish_reason=reason or ("tool_calls" if m.tool_calls else "stop"))
        for i, m in enumerate(models)
    ]
    actor.inspect_choices(Box(choices=choices))


def _choose(actor, history, model, *, tools=None, compacted=False):
    before = deepcopy(history), model.model_dump()
    assert actor.choose(history, model, compacted=compacted, tools=tools) is model
    assert (history, model.model_dump()) == before
    assert actor.position is None and "private" not in repr(vars(actor))


def test_pending_checks_and_final_claim_keep_every_object_unchanged():
    prefix = messages(_page(*_group(10, 11, 12)))
    actor = _new()
    first = _plain(prefix[0])
    _inspect(actor, first)
    _choose(actor, [], first, tools=_tools())
    assert actor.latest == decision_review.review(prefix[:1])
    prefix[0]["token_count"] = 17
    model = _Model(**_msg(), tool_calls=None)
    _inspect(actor, model)
    assert actor.latest is None
    _choose(actor, prefix, model)
    assert actor.latest == decision_review.review([*prefix, _msg()])
    assert actor.latest["cart_claim"]["state"] == "count_only" and actor.observed == 2 and not actor.active
    _choose(actor, prefix, model)
    assert actor.latest is None and actor.observed == 2


@pytest.mark.parametrize("reason", ["length", "content_filter", "refusal", "tool_calls", "other"])
def test_nonstop_answer_cannot_trigger_review(reason):
    actor = _new()
    model = _Model(**_msg(), tool_calls=None)
    _inspect(actor, model, reason=reason)
    _choose(actor, [], model)
    assert not actor.active and actor.latest is None


@pytest.mark.parametrize(
    "case",
    [
        "multiple",
        "skipped",
        "repeated",
        "signed",
        "changed",
        "count",
        "prior",
        "approval",
        "compacted",
        "failed",
    ],
)
def test_do_not_review_an_incomplete_or_changed_final_answer(case):
    actor = _new(**({"tool_decisions": []} if case == "approval" else {}))
    m = _Model(**_msg(), tool_calls=None)
    if case == "signed":
        m.thought_signature = "private"
    if case == "multiple":
        _inspect(actor, m, deepcopy(m))
    elif case != "skipped":
        _inspect(actor, m)
    if case == "repeated":
        _inspect(actor, m)
    if case == "changed":
        m.content += " changed"
    if case == "count":
        m.token_count = True
    if case == "failed":
        m.model_dump = lambda **_: 1 / 0
        assert actor.choose([], m, compacted=False, tools=None) is m
    else:
        prior = [{"role": "assistant", "content": "old"}] if case == "prior" else []
        _choose(actor, prior, m, compacted=case == "compacted")
    assert not actor.active and actor.latest is None and not actor.observed


@pytest.mark.parametrize(
    "case", ["unadvertised", "repeated", "partial", "skipped", "stale", "signed", "changed", "normal"]
)
def test_require_exact_tool_choice_fold(case):
    actor = _new()
    # The host adds its count cache only after appending an SDK message.
    request = {k: v for k, v in _quote()[-1].items() if k != "token_count"}
    first = _plain(request)
    second = deepcopy(first)
    first.content, second.content = "private-", "message"
    first.tool_calls[0].index = 0
    second.tool_calls[0].index = 1
    second.tool_calls[0].id = "second"
    if case == "signed":
        second.thought_signature = "private"
    if case == "stale":
        second.tool_calls[0].index = 0
    if case != "skipped":
        _inspect(actor, first, second, reason="length" if case == "partial" else None)
    merged = deepcopy(first)
    merged.tool_calls += second.tool_calls
    merged.content += second.content
    if case == "changed":
        merged.content += "."
    tools = {"unadvertised": [], "repeated": _tools() * 2}.get(case, _tools())
    _choose(actor, [], merged, tools=tools)
    if case == "normal":
        assert actor.active and actor.latest["requests"] == 2
    else:
        assert not actor.active and actor.latest is None and actor.observed == 0
