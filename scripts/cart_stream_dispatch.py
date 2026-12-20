"""Run the pinned Holmes _call_stream on synthetic LiteLLM completions and local tools.

The model, compacting decision, tracing, approval decision and token issuer
are fixtures. No saved messages, external services or credentials are used.
"""

from __future__ import annotations

import argparse
import ast
import concurrent.futures
import json
import os
import sys
import time
from collections import Counter
from contextlib import nullcontext
from copy import deepcopy
from importlib.metadata import version
from pathlib import Path
from threading import Event
from types import SimpleNamespace as Box
from unittest.mock import patch

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import cart_slice_dispatch as study
from scripts import cart_stream_source as overlay
from triage import (
    cart_feedback,
    coach_feedback,
    dispatch_response,
    holmes_io,
    log_precision,
    service_decision,
)

_VERSIONS = {"litellm": "1.103.5", "openai": "2.44.0", "pydantic": "2.13.4"}
_JQ = study.window.trial._TOOL
_LOG = cart_feedback.TOOL
_ARGS = {**study.caller.cart.pages._ARGS, "exclude_filter": None}
_MIX = ("original", "target", "compacted", "metadata", "other_choice", "approval")


def _require(ok):
    if not ok:
        raise ValueError("unexpected synthetic stream")


def _ignore(*a, **kw):
    return None


class _Row(Box):
    def model_dump(self):
        return vars(self).copy()


class _Stats(_Row):
    total_tokens = total_cost = completion_tokens = prompt_tokens = 0

    @classmethod
    def from_response(cls, response):
        return cls()

    def __add__(self, _other):
        return self


def _compile(
    source,
    enabled,
    *,
    shadow=False,
    log_prompt=False,
    verified_prompt=False,
    endpoint_followup=False,
    log_followup=False,
    symptom_scope=False,
    repair_guidance=False,
    cart_counts=False,
    metadata_followup=False,
    log_count_guide=False,
    log_display_guide=False,
    window_bounds=False,
    window_fractional_only=False,
    window_sources=False,
):
    """Keep the full method including choice folding, terminal handling and approval staging."""
    text = overlay.checked(source, enabled=enabled, shadow=shadow)
    for followup in (
        endpoint_followup,
        log_followup,
        symptom_scope,
        repair_guidance,
        cart_counts,
        metadata_followup,
        log_count_guide,
        log_display_guide,
    ):
        _require(type(followup) is bool and (not followup or verified_prompt is True))
    _require(type(window_bounds) is bool)
    _require(type(window_sources) is bool and (not window_sources or window_bounds))
    _require(type(window_fractional_only) is bool and (not window_fractional_only or window_bounds))
    wire = "messages"
    if log_prompt or verified_prompt:
        _require(not (log_prompt and verified_prompt))
        reader = "next_verified_input" if verified_prompt else "next_log_input"
        option = ", endpoint_followup=True" if endpoint_followup else ""
        if log_followup:
            option += ", log_followup=True"
        if symptom_scope:
            option += ", symptom_scope=True"
        if repair_guidance:
            option += ", repair_guidance=True"
        if cart_counts:
            option += ", cart_counts=True"
        if metadata_followup:
            option += ", metadata_followup=True"
        if log_count_guide:
            option += ", log_count_guide=True"
        if log_display_guide:
            option += ", log_display_guide=True"
        # Lab only. Keep the provider's user-tag handling after the temporary edit.
        origin = "messages=parse_messages_tags(messages),"
        _require(enabled and shadow and text.count(origin) == 1)
        wire = (
            f"cart_selector.{reader}(messages, "
            f"compacted=limit_result.conversation_history_compacted, max_added_bytes=1024{option}) or messages"
        )
        text=text.replace(origin, f"messages=parse_messages_tags({wire}),")
    if window_bounds:
        text = overlay.with_windows(
            text, wire, fractional_only=window_fractional_only, source_status=window_sources
        )
    tree = ast.parse(text)
    (merge,) = [v for v in tree.body if getattr(v, "name", None) == "_merge_choices"]
    (cls,) = [v for v in tree.body if getattr(v, "name", None) == "ToolCallingLLM"]
    parts = {
        "_call_stream",
        "_emit_token_count",
        "find_assistant_tool_call_request",
        "_execute_tool_decisions",
        "_resolve_orphaned_tool_calls",
    }
    methods = [v for v in cls.body if getattr(v, "name", None) in parts]
    _require(len(methods) == len(parts))
    module = ast.Module(body=[merge, *methods], type_ignores=[])
    keys = {n.id for n in ast.walk(module) if isinstance(n, ast.Name) and n.id.startswith("ATTR_GEN_AI_")}
    return compile(module, overlay._FILE, "exec"), keys


def _load(program, status):
    code, keys = program
    env = {
        "concurrent": concurrent,
        "time": time,
        "logging": Box(debug=_ignore, info=_ignore),
        "StructuredToolResultStatus": status,
        "PendingToolApproval": _Row,
        "RequestStats": _Stats,
        "StreamMessage": Box,
        "StreamEvents": Box(
            START_TOOL="start", TOOL_RESULT="result", ANSWER_END="end", APPROVAL_REQUIRED="pause"
        ),
        "extract_bash_session_prefixes_by_agent": lambda _: {},
        "rate_limit_retry_scope": lambda **_: nullcontext(),
        "check_compaction_needed": _ignore,
        "parse_messages_tags": lambda m: m,
        "RESET_REPEATED_TOOL_CALL_CHECK_AFTER_COMPACTION": False,
        "TEMPERATURE": 0,
        "LOG_LLM_USAGE_RESPONSE": False,
        "TracingFactory": Box(get_metrics=_ignore),
        "HOLMES_LANGFUSE_ATTRIBUTES": True,
        "LLMRetryCancelled": RuntimeError,
        "_is_robusta_refusal": lambda *_: False,
        "BadRequestError": ValueError,
    }
    env.update({key: key for key in keys})
    exec(code, env)  # noqa: S102 - only digest-checked upstream definitions and the fixed overlay
    return env


def _response(batch, split, *, other_choice=False):
    from litellm.types.utils import ModelResponse

    if split:
        parts = [dict(batch, tool_calls=[r]) for r in batch["tool_calls"]]
    else:
        parts = [batch]
    if other_choice:
        parts[1]["provider_specific_fields"] = {"signature": "fixture"}
    reason = "tool_calls" if batch.get("tool_calls") else "stop"
    choices = [
        {"index": i, "message": deepcopy(part), "finish_reason": reason} for i, part in enumerate(parts)
    ]
    return ModelResponse(choices=choices)


def _log_call():
    fn = {"name": _LOG, "arguments": json.dumps(_ARGS)}
    return {"role": "assistant", "tool_calls": [{"type": "function", "id": "entry", "function": fn}]}


class _Exchange:
    def __init__(self, original, expected, arm, reverse, *, split=True, profile=None, answer="done"):
        self.answer = answer
        self.profile = profile
        self.entry = _log_call()
        if profile:
            for batch in (self.entry, original, expected):
                profile.decorate(batch)
        self.split = split
        self.arm = arm
        self.expected = expected
        self.original = original
        self.history = None
        self.completions = []
        self.outputs = []
        self.issuer = []
        self.workers = []
        self.starts = []
        self.results = []
        self.order = [c["id"] for c in expected["tool_calls"]]
        if reverse:
            self.order.reverse()
        self.first_done = Event()

    def visible(self, message):
        return self.profile.visible(message) if self.profile else message

    def completion(self, *, messages, **kw):
        _require(kw["stream"] is False and len(self.completions) < 3)
        turn = len(self.completions)
        if turn == 1:
            _require(messages[-1]["tool_call_id"] == "entry" and len(messages) == 2)
        if turn == 2:
            _require(self.arm != "approval" and len(messages) == 5)
            _require(holmes_io._same_json(self.visible(messages[2]), self.expected))
        batch = (self.entry, self.original, {"role": "assistant", "content": self.answer})[turn]
        response = _response(
            batch, turn == 1 and self.split, other_choice=turn == 1 and self.arm == "other_choice"
        )
        if turn == 1:
            _require(len(response.choices) == 1 + int(self.split))
            calls = [call.model_dump() for c in response.choices for call in c.message.tool_calls]
            _require(holmes_io._same_json(calls, self.original["tool_calls"]))
        self.completions.append(response)
        return response

    def compact(self, *, messages, **kw):
        flag = self.arm == "compacted" and not self.completions
        return Box(
            messages=messages,
            metadata={},
            events=[],
            compaction_usage=None,
            conversation_history_compacted=flag,
            tokens=_Row(),
            max_context_size=1000000,
            maximum_output_token=512,
        )

    def mint(self, **kw):
        # Record what Holmes would bind. Do not create a usable credential.
        self.issuer.append(kw)
        return "synthetic-only"

    def log(self, **kw):
        if "input" in kw:
            self.outputs.append(deepcopy(kw["output"]["tool_calls"]))

    def count(self, messages, *args):
        self.history = messages
        if self.profile:
            return self.profile.emit(messages, *args)
        return Box(event="count")

    def invoke(self, api, **kw):
        try:
            return self._invoke(api, **kw)
        except Exception:
            self.first_done.set()
            raise

    def _invoke(self, api, tool_to_call, previous_tool_calls, **kw):
        label = tool_to_call.id
        if label == self.order[1]:
            _require(self.first_done.wait(timeout=15))
        index = 0 if label == "entry" else 2
        batch = self.entry if not index else self.expected
        _require(holmes_io._same_json(self.visible(self.history[index]), batch))
        (row,) = [r for r in batch["tool_calls"] if r["id"] == label]
        _require(tool_to_call.function.arguments == row["function"]["arguments"])
        _require(tool_to_call.function.name == row["function"]["name"] and kw["enable_tool_approval"])
        self.workers.append(label)
        if self.arm == "approval" and label == "slice":
            args = holmes_io.parse_object(tool_to_call.function.arguments)
            status = type(api.structured_type(status="success").status)
            return api.result_type(
                tool_call_id=label,
                tool_name=_JQ,
                description="fixture",
                result=api.structured_type(status=status.APPROVAL_REQUIRED, params=args),
            )
        return api.invoke(tool_to_call, previous_tool_calls, **kw)

    def drive(self, programs, api):
        status = type(api.structured_type(status="success").status)
        env = _load(programs[self.arm != "original"], status)
        env.update(
            mint_token=self.mint,
            compact_if_necessary=self.compact,
            build_stream_event_token_count=lambda **_: Box(event="count"),
        )
        host = Box(
            max_steps=3,
            llm=Box(model="synthetic", completion=self.completion),
            _get_tools=lambda: [{"function": {"name": n}} for n in (_LOG, _JQ)],
            _invoke_llm_tool_call=lambda **kw: self.invoke(api, **kw),
            _emit_token_count=self.count,
        )
        if self.profile:
            self.profile.bind(env, host)
        host.find_assistant_tool_call_request = env["find_assistant_tool_call_request"].__get__(host)
        span = Box(log=_ignore, start_span=lambda **kw: nullcontext(Box(log=self.log)))
        terminal = None
        for event in env["_call_stream"](host, _Stats(), trace_span=span, enable_tool_approval=True):
            _require(terminal is None)
            if event.event == "start":
                self.starts.append(event.data["id"])
            elif event.event == "result":
                self.results.append(event.data)
                if event.data["tool_call_id"] == self.order[0]:
                    self.first_done.set()
            elif event.event in ("end", "pause"):
                terminal = event
            else:
                _require(event.event == "count")
        _require(terminal and terminal.data["messages"] is self.history)
        return terminal


def _verify(session, terminal, exchange, calls, original, expected, mode):
    pause = exchange.arm == "approval"
    count = 2 if pause else 3
    _require(terminal.event == ("pause" if pause else "end"))
    _require(terminal.data["num_llm_calls"] == len(exchange.completions) == len(exchange.outputs) == count)
    _require(exchange.starts == ["entry", *[c["id"] for c in expected["tool_calls"]]])
    _require(exchange.workers == ["entry", *exchange.order] == [r["tool_call_id"] for r in exchange.results])
    _require(sorted(calls) == (["service"] if pause else ["service", "slice"]))
    response = exchange.completions[1].choices[0].message
    _require(holmes_io._same_json(response.model_dump(**dispatch_response._WIRE), original))
    _require(holmes_io._same_json(exchange.outputs[1], original["tool_calls"]))
    visible = deepcopy(exchange.visible(exchange.history[2]))
    (row,) = [r for r in visible["tool_calls"] if r["id"] == "slice"]
    if pause:
        _require(row.pop("pending_approval") is True and row.pop("approval_token") == "synthetic-only")
        (shown,) = terminal.data["pending_approvals"]
        _require(shown["tool_call_id"] == "slice" and shown["tool_name"] == _JQ)
        args = row["function"]["arguments"]
        _require(holmes_io._same_json(shown["params"], holmes_io.parse_object(args)))
        _require(exchange.issuer == [{"tool_call_id": "slice", "tool_name": _JQ, "args_json": args}])
        _require(len(exchange.history) == 4 and exchange.history[3]["tool_call_id"] == "service")
    else:
        _require(
            not exchange.issuer and len(exchange.history) == 6 and terminal.data["content"] == exchange.answer
        )
        _require(holmes_io._same_json(terminal.data["tool_calls"], exchange.results))
    _require(holmes_io._same_json(visible, expected))
    receipts = {r["tool_call_id"]: r for r in exchange.results}
    for reply in exchange.history[3 : 4 if pause else 5]:
        cid = reply["tool_call_id"]
        (req,) = [r for r in expected["tool_calls"] if r["id"] == cid]
        _require(coach_feedback.bound(req, reply, receipts[cid]))
    counts = Counter(
        cases=1,
        worker_calls=len(exchange.workers),
        backend_calls=1 + len(calls),
        changed=original != expected,
        approvals=pause,
        completions=count,
    )
    if not pause:
        view = service_decision.preview(exchange.history, session.name, budget=0).summary
        truth = study.window._truth(mode)
        outcome = study.window.trial._outcome(view)
        _require(outcome == (truth if original != expected else "review"))
        counts[study.window._score(outcome, truth)] += 1
    return counts


def _exercise(
    programs,
    session,
    logs,
    lines,
    mode,
    wrapped,
    reverse,
    arm,
    *,
    split=True,
    swap=False,
    resume=None,
    profile=None,
    keep_original=False,
    answer="done",
):
    api = session.api
    name = session.name
    ready = arm in ("target", "approval") and not keep_original
    target = name if ready else None
    original = study._batch(name, wrapped, False)
    if arm == "metadata":
        original["tool_calls"][0]["provider_specific_fields"] = {"signature": "fixture"}
    expected = study._batch(name, wrapped, True, target=target) if ready else deepcopy(original)
    if swap:
        original["tool_calls"].reverse()
        expected["tool_calls"].reverse()
    exchange = _Exchange(original, expected, arm, reverse, split=split, profile=profile, answer=answer)
    fixture, objects = study._world(name, mode, 3)
    backend, calls = study._backend(session, fixture, objects, wrapped, ready, target)
    executor = api.invoke.__self__.tool_executor
    tools = study.window.workers._tools(api, backend)
    logging = tools[_LOG] = executor.get_tool_by_name(_LOG)
    received = []

    def fetch(params):
        _require(holmes_io._same_json(params.model_dump(), _ARGS))
        text, positions = study.caller.cart.logs_trial._render(logs, lines, _ARGS, "open")
        _require(len(positions) == 39)
        received.append(1)
        return api.structured_type(status="success", params=_ARGS, data=text, return_code=0)

    with (
        patch.object(logging._toolset, "fetch_pod_logs", fetch),
        patch.object(executor, "get_tool_by_name", lambda name, **kw: tools[name]),
    ):
        terminal = exchange.drive(programs, api)
        counts = _verify(session, terminal, exchange, calls, original, expected, mode)
        if resume is not None:
            _require(arm == "approval")
            resume(exchange, calls)
    _require(received == [1] and not api.counts.errors and not api.counts.backend_calls)
    return counts


def _construction():
    # Distinguish fields present on an SDK object from those lost while
    # constructing it. No post-construction check can certify an unsigned wire.
    from triage import cart_stream

    counts = Counter()
    for field in ("signature", "thought_signature", "provider_specific_fields"):
        for level in ("message", "tool", "function"):
            source = study._batch("shippingservice", False, False)
            call = source["tool_calls"][0]
            node = {"message": source, "tool": call, "function": call["function"]}[level]
            node[field] = {"signature": "fixture"}
            msg = _response(source, False).choices[0].message
            visible = "fixture" in json.dumps(msg.model_dump())
            _require(visible == (level != "function"))
            _require(cart_stream._eligible(msg) != visible)
            counts["detectable" if visible else "lost_in_constructor"] += 1
    return counts


def reproduce(source, logs_source, jq, *, resume=False, cache_source=None):
    _require(not (resume and cache_source))
    _require(all(version(k) == v for k, v in _VERSIONS.items()))
    _require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    template = study.window.controls.queries._templates(source)["jq"]
    api = study.window.controls.coach_dispatch._dispatcher(source)
    logs = study.caller.cart.logs_trial.pinned._load(logs_source)
    programs = {flag: _compile(source, flag) for flag in (False, True)}
    totals = {arm: Counter() for arm in _MIX}
    if cache_source:
        from scripts import cart_stream_cache

        count = cart_stream_cache.load(cache_source)
        totals = {key: Counter() for key in cart_stream_cache.PROFILES}
    if resume:
        from scripts import cart_stream_resume

        models = cart_stream_resume._models(source)
        groups = {}
    with study.window.controls.table._sandbox(jq, query_tools=True) as folder:
        for case in study._CASES:
            lines = study.caller.cart.logs_trial.retained._parse(
                logs, study.caller.cart._wire(case), study.caller.cart.pages._POD
            )
            session = Box(api=api, folder=folder, template=template, name=study.caller._EXPECTED[case])
            if cache_source:
                cart_stream_cache.compare(programs, session, logs, lines, count, totals)
                continue
            if resume:
                cart_stream_resume.compare(programs, session, logs, lines, models, groups)
                continue
            for mode in ("aligned", "slice_port"):
                for wrapped in (False, True):
                    for reverse in (False, True):
                        for arm in _MIX:
                            totals[arm].update(
                                _exercise(programs, session, logs, lines, mode, wrapped, reverse, arm)
                            )
    if cache_source:
        return {
            "holmes_ref": log_precision.SHA,
            "dependencies": _VERSIONS,
            "model_calls": 0,
            "counter_source": cart_stream_cache.SHA,
            "arms": totals,
        }
    if resume:
        return {
            "holmes_ref": log_precision.SHA,
            "dependencies": _VERSIONS,
            "model_calls": 0,
            "layouts": cart_stream_resume.summarize(groups),
        }
    return {
        "holmes_ref": log_precision.SHA,
        "dependencies": _VERSIONS,
        "model_calls": 0,
        "construction": _construction(),
        "arms": totals,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for field in ("source", "logs-source", "jq", "out"):
        parser.add_argument("--" + field, type=Path, required=True)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--cache-source", type=Path, help="exercise pinned llm.py token cache and tool indices"
    )
    modes.add_argument(
        "--resume", action="store_true", help="compare layouts and three simulated continuations"
    )
    args = parser.parse_args(argv)
    try:
        _require(not args.out.exists() and not args.out.is_symlink())
        result = reproduce(
            args.source, args.logs_source, args.jq, resume=args.resume, cache_source=args.cache_source
        )
        with args.out.open("x", encoding="utf8", newline="\n") as output:
            output.write(json.dumps(result, indent=2, sort_keys=True) + "\n")
    except Exception:  # noqa: BLE001 - suppress paths and synthetic tool output
        parser.exit(2, "Could not verify cart stream controls.\n")
    print(json.dumps(next(iter(result["layouts"].values())) if args.resume else result["arms"]))


if __name__ == "__main__":
    main()
