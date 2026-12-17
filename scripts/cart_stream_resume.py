"""Fork a simulated approval hold and test regular completion, refusal and abandonment."""

from __future__ import annotations

import ast
from collections import Counter
from contextlib import nullcontext
from copy import deepcopy
from functools import partial
from types import SimpleNamespace as Box

from scripts import cart_stream_dispatch as loop
from triage import coach_feedback, holmes_io, log_feedback, service_decision

_ACTIONS = ("allow", "deny", "abandon")


def _require(ok):
    if not ok:
        raise ValueError("unexpected synthetic continuation")


def _models(source):
    import typing

    from openai.types.chat.chat_completion_message_tool_call import (
        ChatCompletionMessageToolCall,
    )
    from pydantic import BaseModel

    files = log_feedback.verified(source)
    env = {
        "ChatCompletionMessageToolCall": ChatCompletionMessageToolCall,
        "BaseModel": BaseModel,
        **{k: getattr(typing, k) for k in ("Dict", "List", "Any", "Optional")},
    }
    for file, name in (
        ("core/models.py", "ToolApprovalDecision"),
        (loop.overlay._FILE, "ToolCallWithDecision"),
    ):
        source_tree = ast.parse(files[file])
        (cls,) = [v for v in source_tree.body if isinstance(v, ast.ClassDef) and v.name == name]
        code = ast.Module(body=[cls], type_ignores=[])
        exec(compile(code, file, "exec", dont_inherit=True), env)  # noqa: S102 - definitions from pinned source
    return {
        name: env[name]
        for name in ("ChatCompletionMessageToolCall", "ToolApprovalDecision", "ToolCallWithDecision")
    }


def _result(events, pending, expected, service, mode, action):
    _require(action in _ACTIONS)
    _require([ev.event for ev in events] == ["result", "count", "end"])
    record = events[0].data
    end = events[-1].data
    _require(holmes_io._same_json(end["tool_calls"], [record]))
    _require(end["num_llm_calls"] == 3 and end["content"] == "done")
    messages = end["messages"]
    _require(holmes_io._same_json(messages[:2], pending[:2]))
    _require(holmes_io._same_json(messages[2], expected))
    _require(holmes_io._same_json(messages[4], pending[3]))
    _require(len(messages) == (7 if action == "abandon" else 6))
    if action == "abandon":
        _require(messages[5] == {"role": "user", "content": "next"})
    reply = messages[3]
    _require(record["tool_call_id"] == reply["tool_call_id"] == "slice")
    _require(record["tool_name"] == reply["name"] == loop._JQ)
    state = service_decision.preview(messages, service, budget=0).summary
    if action == "allow":
        (req,) = [r for r in expected["tool_calls"] if r["id"] == "slice"]
        _require(coach_feedback.bound(req, reply, record))
        _require(loop.study.window.trial._outcome(state) == loop.study.window._truth(mode))
    else:
        _require(record["result"]["status"] == "error")
        message = record["result"]["error"]
        prefix = (
            "Tool execution was denied by the user." if action == "deny" else "Tool execution was cancelled"
        )
        _require(message.startswith(prefix) and message in reply["content"])
        _require(state["need"] == "slice" and not state["evidence"]["slice"])
        _require(state["target_ready"] is state["slice_basis"] is None)
    return Counter(cases=1, confirmed=action == "allow", held=action != "allow")


def _resume(action, program, models, session, mode, exchange, calls):
    api = session.api
    state = type(api.structured_type(status="success").status)
    env = loop._load(program, state)
    (stamp,) = exchange.issuer
    verified = []
    resumed = []
    start = len(calls)

    def verify(token, **kwargs):
        # The test double only compares the exact issuance arguments.
        _require(token == "synthetic-only" and kwargs == stamp)
        verified.append(1)

    def worker(tool_to_call, previous_tool_calls, **kwargs):
        _require(action == "allow" and not resumed and previous_tool_calls == [])
        _require(kwargs["user_approved"] is True and kwargs["enable_tool_approval"] is True)
        _require(tool_to_call.id == stamp["tool_call_id"] and tool_to_call.function.name == stamp["tool_name"])
        _require(tool_to_call.function.arguments == stamp["args_json"])
        resumed.append(1)
        return api.invoke(tool_to_call, previous_tool_calls, **kwargs)

    env.update(
        models,
        verify_token=verify,
        parse_oauth_decision=loop._ignore,
        ToolCallResult=api.result_type,
        StructuredToolResult=api.structured_type,
        compact_if_necessary=exchange.compact,
    )
    decision = models["ToolApprovalDecision"](tool_call_id="slice", approved=action == "allow")
    host = Box(
        max_steps=3,
        llm=Box(
            model="synthetic",
            completion=lambda **kw: loop._response({"role": "assistant", "content": "done"}, False),
        ),
        _get_tools=list,
        _supports_vision=lambda: False,
        _invoke_llm_tool_call=worker,
        _emit_token_count=lambda *_: Box(event="count"),
    )
    for name in ("_execute_tool_decisions", "_resolve_orphaned_tool_calls"):
        setattr(host, name, env[name].__get__(host))
    span = Box(log=loop._ignore, start_span=lambda **kw: nullcontext(Box(log=loop._ignore)))
    messages = deepcopy(exchange.history)
    if action == "abandon":
        messages.append({"role": "user", "content": "next"})
    events = list(
        env["_call_stream"](
            host,
            loop._Stats(),
            msgs=messages,
            trace_span=span,
            enable_tool_approval=True,
            tool_decisions=None if action == "abandon" else [decision],
            iteration_offset=2,
            tool_number_offset=3,
        )
    )
    _require(verified == ([] if action == "abandon" else [1]))
    _require(resumed == ([1] if action == "allow" else []))
    _require(calls[start:] == (["slice"] if action == "allow" else []))
    counts = _result(events, exchange.history, exchange.expected, session.name, mode, action)
    counts.update(reissued=len(resumed), checked=len(verified), backend_calls=len(calls) - start)
    return counts


def _fork(program, models, session, mode, totals, exchange, calls):
    before = deepcopy(exchange.history)
    for action in _ACTIONS:
        totals[action].update(_resume(action, program, models, session, mode, exchange, calls))
        _require(holmes_io._same_json(before, exchange.history))


def _layouts():
    for split in (False, True):
        for first in (False, True):
            layout = ("split" if split else "single") + ("_slice_first" if first else "_service_first")
            yield layout, split, first


def compare(programs, session, logs, lines, models, totals):
    for layout, split, first in _layouts():
        group = totals.setdefault(layout, {k: Counter() for k in ("target", "pause", *_ACTIONS)})
        for mode in ("aligned", "slice_port"):
            for wrapped in (False, True):
                base = loop.study._batch(session.name, wrapped, False)
                swap = (base["tool_calls"][0]["id"] == "slice") != first
                for reverse in (False, True):
                    fork = partial(_fork, programs[True], models, session, mode, group)
                    for arm in ("target", "approval"):
                        stats = loop._exercise(
                            programs,
                            session,
                            logs,
                            lines,
                            mode,
                            wrapped,
                            reverse,
                            arm,
                            split=split,
                            swap=swap,
                            resume=fork if arm == "approval" else None,
                        )
                        group["target" if arm == "target" else "pause"].update(stats)


def summarize(totals):
    rows = list(totals.values())
    _require(totals.keys() == {k for k, _, _ in _layouts()})
    _require(all(group == rows[0] for group in rows))
    _require(all(group.keys() == {"target", "pause", *_ACTIONS} for group in rows))
    _require(all(r["cases"] > 0 and r["cases"] == rows[0]["target"]["cases"] for r in rows[0].values()))
    return totals
