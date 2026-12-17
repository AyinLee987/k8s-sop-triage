"""The diagnostic observer cannot return an edited object, even for a ready draft."""

from copy import deepcopy
from types import SimpleNamespace as Box

import pytest
from test_cart_slice_draft import _logs
from test_cart_stream import _ARGS, _NAME, _plain
from test_dispatch_budget import _quote
from test_dispatch_draft_mixed import _mixed
from test_endpoint_dispatch import SECOND, _bad
from test_endpoint_query import query
from test_log_filter_guard import CONFLICT
from test_table_columns import _service
from test_table_dispatch import _prefix, _reduced
from test_trajectory_cost import result

from scripts.cart_slice_dispatch import _batch
from triage import dispatch_budget as budget
from triage import dispatch_shadow, holmes_io


def _tools():
    return [{"function": {"name": k}} for k in (budget.JQ, budget.TABLE, budget.LOG)]


def _cart():
    return [*_logs(), _batch(_NAME, False, False)]


def _run(messages, *, options=None, missing=False, tools=None, compact_at=None):
    before = deepcopy(messages)
    start = next(i for i, m in enumerate(messages) if m["role"] == "assistant")
    actor = dispatch_shadow.ShadowStream(messages[:start], **{**_ARGS, **(options or {})})
    turn = 0
    for i, msg in enumerate(messages):
        if msg["role"] != "assistant":
            continue
        turn += 1
        pending = _plain({k: v for k, v in msg.items() if k != "token_count"})
        saved = pending.model_dump()
        if not missing:
            actor.inspect_choices(Box(choices=[Box(message=pending)]))
        answer = actor.choose(
            messages[:i], pending, compacted=turn == compact_at, tools=_tools() if tools is None else tools
        )
        assert answer is pending and holmes_io._same_json(saved, pending.model_dump())
    assert holmes_io._same_json(before, messages)
    assert actor.position is None and "private" not in repr(vars(actor))
    return actor


@pytest.mark.parametrize(
    "make,key,first,turn",
    [
        (_cart, "caller_ports", ("caller", "fields", "all"), 2),
        (_quote, "quote_log", ("all",), 1),
        (lambda: _prefix([_bad()], [query(SECOND)]), "address_field", ("fields", "all"), 2),
        (lambda: _prefix([_service()], [_reduced()]), "table_fields", ("fields", "all"), 2),
    ],
)
def test_shadow_never_replaces_or_mutates_the_request(make, key, first, turn):
    observer = _run(make())
    assert observer.active and observer.observed == turn and observer.candidates == 1
    assert observer.first == observer.isolated
    assert {k: v.kind for k, v in observer.first.items()} == dict.fromkeys(first, key)


def test_multiple_edits_and_a_sibling_warning_do_not_mix():
    session = _run(_mixed()[0])
    assert session.observed == 3 and not session.first
    event = _run(_prefix([_service()], [result(params=CONFLICT), _reduced()]))
    assert event.first["fields"].sibling_notices == 1 and not event.isolated


@pytest.mark.parametrize("before", [True, False])
def test_history_cannot_resume_after_compaction(before):
    event = _run(_cart(), compact_at=1 if before else 2)
    assert not event.active and not event.first and event.observed == int(not before)


@pytest.mark.parametrize("key", list(_ARGS))
def test_no_recording_after_resume(key):
    observer = _run(_cart(), options={key: [] if _ARGS[key] is None else 1})
    assert not observer.active and not observer.first and not observer.observed


@pytest.mark.parametrize("mode", ("missing", "duplicate", "absent"))
def test_unavailable_tools_and_uninspected_choices_are_not_opportunities(mode):
    tools = _tools()
    if mode == "duplicate":
        tools.append(tools[0])
    if mode == "absent":
        tools.pop(0)
    observer = _run(_cart(), missing=mode == "missing", tools=tools)
    assert not observer.first and observer.candidates == 0


@pytest.mark.parametrize("change", ("id", "space", "order", "double", "foreign", "ok"))
def test_fold_must_keep_every_call_in_inspected_order(change):
    messages = _prefix([_service()], [result(params=CONFLICT), _reduced()])
    actor = _run(messages[:-1])
    pending = _plain({k: v for k, v in messages[-1].items() if k != "token_count"})
    choices = []
    for call in pending.tool_calls:
        part = deepcopy(pending)
        part.tool_calls = [deepcopy(call)]
        choices.append(Box(message=part))
    if change == "foreign":
        choices[1].message.signature = "fixture"
    actor.inspect_choices(Box(choices=choices))
    if change == "double":
        actor.inspect_choices(Box(choices=choices))
    if change == "order":
        pending.tool_calls.reverse()
    if change == "space":
        pending.tool_calls[1].function.arguments += " "
    if change == "id":
        pending.tool_calls[0].id = "changed"
    assert actor.choose(messages[:-1], pending, compacted=False, tools=_tools()) is pending
    assert actor.active == bool(actor.first) == (change == "ok")


def test_planner_error_does_not_escape_or_retain_private_data(monkeypatch):
    def fail(*args):
        raise RuntimeError("private-data")

    monkeypatch.setattr(budget, "observe", fail)
    instance = _run(_quote())
    assert not instance.active and not instance.observed and not instance.first
