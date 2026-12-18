"""Up to three fixed synthetic batches through the pinned SDK and cached Holmes stream.

Inputs, backend expectations and outcomes are provided only by the fixture
driver. No archived data, external models, signature handling or real tools.
"""

from __future__ import annotations

from contextlib import nullcontext
from copy import deepcopy
from threading import Event
from types import SimpleNamespace as Box
from unittest.mock import patch

from scripts import cart_stream_cache as cache
from scripts import cart_stream_dispatch as loop
from scripts import dispatch_draft_controls as mixed
from scripts import dispatch_pool_controls as pool
from triage import cart_stream, dispatch_response, dispatch_shadow, holmes_io

_require = loop._require


class _Policy(dispatch_shadow.ShadowStream):
    """Test-only selection of one isolated table, address or quoting repair."""

    def __init__(self, *args, policy, **kwargs):
        super().__init__(*args, **kwargs)
        self.policy = policy

    def _select(self, history, message, tools):
        super()._select(history, message, tools)
        event = self.isolated.get(self.policy)
        if not self.active or not event or event.turn != self.observed or event.kind == "caller_ports":
            return message
        draft = dispatch_response.prepare(history, message, projections_only=self.policy == "fields")
        if (
            draft.state == "ready"
            and draft.positions == (event.position,)
            and cart_stream._eligible(draft.message)
        ):
            self.active = False
            self.position = event.position
            return draft.message
        return message


class _Envelope(cache.Profile):
    def __init__(self, count, policy, selector=None):
        super().__init__("combined", count)
        self.policy = policy
        self.answer = "done"
        self.guard = None
        self.selector = selector
        self.inputs = []
        self.replies = []
        self.completed = []
        self.starts = []
        self.workers = []
        self.gates = {}

    def factory(self, *args, **kwargs):
        _require(self.guard is None)
        if self.selector is not None:
            self.guard = self.selector(*args, **kwargs)
        elif self.policy == "observe":
            self.guard = dispatch_shadow.ShadowStream(*args, **kwargs)
        else:
            _require(self.policy in ("fields", "all"))
            self.guard = _Policy(*args, policy=self.policy, **kwargs)
        return self.guard

    def prepare(self, batches, expected, reverse):
        _require(len(batches) in (1, 2, 3))
        self.batches = deepcopy(batches)
        self.expected = deepcopy(expected)
        self.schedule = []
        for original, selected in zip(self.batches, self.expected, strict=True):
            self.decorate(original)
            self.decorate(selected)
            labels = [r["id"] for r in original["tool_calls"]]
            _require(labels == [r["id"] for r in selected["tool_calls"]])
            self.schedule.extend(reversed(labels) if reverse else labels)
        self.gates = {k: Event() for k in self.schedule}
        _require(len(self.gates) == len(self.schedule))
        self.gates[self.schedule[0]].set()

    def allow_final_read(self, batch):
        # Extend only after all original batches have fully returned. The
        # callback gets a transcript, never a mode, an answer key or a guard.
        _require(len(self.batches) == len(self.inputs) in (1, 2) and self.schedule == self.workers)
        _require(len(self.completed) == len(self.schedule))
        (request,) = batch["tool_calls"]
        label = request["id"]
        _require(label not in self.gates)
        selected = deepcopy(batch)
        self.decorate(selected)
        self.batches.append(selected)
        self.expected.append(deepcopy(selected))
        self.schedule.append(label)
        self.gates[label] = Event()
        self.gates[label].set()

    def completion(self, *, messages, **kwargs):
        turn = len(self.inputs)
        _require(kwargs["stream"] is False and turn <= len(self.batches))
        _require(sum(m["role"] == "assistant" for m in messages) == turn)
        if turn:
            _require(self.history is messages)
            seen = [self.visible(m) for m in messages if m["role"] == "assistant"]
            _require(holmes_io._same_json(seen, list(self.expected[:turn])))
        batch = (
            self.batches[turn] if turn < len(self.batches) else {"role": "assistant", "content": self.answer}
        )
        response = loop._response(batch, False)
        _require(holmes_io._same_json(response.choices[0].message.model_dump(**dispatch_response._WIRE), batch))
        self.inputs.append(response)
        return response

    def worker(self, api, tool_to_call, previous_tool_calls, **kwargs):
        label = tool_to_call.id
        _require(self.gates[label].wait(timeout=15))
        index = len(self.workers)
        _require(label == self.schedule[index] and len(previous_tool_calls) == index)
        _require(kwargs["enable_tool_approval"])
        turn = len(self.inputs) - 1
        message = [m for m in self.history if m["role"] == "assistant"][-1]
        _require(holmes_io._same_json(self.visible(message), self.expected[turn]))
        (row,) = [r for r in message["tool_calls"] if r["id"] == label]
        _require(holmes_io._same_json(tool_to_call.model_dump(**dispatch_response._WIRE), row))
        self.workers.append(label)
        return api.invoke(tool_to_call, previous_tool_calls, **kwargs)

    def mark(self, messages, *args):
        self.history = messages
        return self.emit(messages, *args)

    def record(self, event):
        if event.event == "start":
            self.starts.append(event.data["id"])
        elif event.event == "result":
            label = self.schedule[len(self.completed)]
            _require(event.data["tool_call_id"] == label and self.history[-1]["tool_call_id"] == label)
            self.completed.append(event.data)
            self.replies.append(deepcopy(self.history[-1]))
            if len(self.completed) < len(self.schedule):
                self.gates[self.schedule[len(self.completed)]].set()
        else:
            _require(event.event == "count")

    def verify(self, terminal, verify_receipt, expected_answer=None):
        n = len(self.batches)
        _require(
            terminal["messages"] is self.history and self.emissions == 2 * n + 1 and len(self.inputs) == n + 1
        )
        target = self.answer if expected_answer is None else expected_answer
        _require(terminal["num_llm_calls"] == n + 1 and terminal["content"] == target)
        if expected_answer is not None:
            # The response object and provider trace remain original. History,
            # its cache, the root span and ANSWER_END must agree on delivery.
            provider = self.inputs[-1].choices[0].message
            _require(provider.content == self.answer and provider.tool_calls is None)
            source = {"role": "assistant", "content": self.answer}
            _require(holmes_io._same_json(provider.model_dump(**dispatch_response._WIRE), source))
            _require(len(self.model_outputs) == n + 1 and self.model_outputs[-1] == self.answer)
            _require(self.delivered == [target] and terminal["metadata"]["finish_reason"] == "stop")
            _require(holmes_io._same_json(self.visible(self.history[-1]), dict(source, content=target)))
        _require(terminal["tool_calls"] == self.completed)
        issued = [r for m in self.expected for r in m["tool_calls"]]
        _require(self.starts == [r["id"] for r in issued] and self.workers == self.schedule)
        for i, original in enumerate(self.batches):
            actual = self.inputs[i].choices[0].message.model_dump(**dispatch_response._WIRE)
            _require(holmes_io._same_json(actual, original))
        results = {}
        for reply, call in zip(self.replies, self.completed, strict=True):
            label = call["tool_call_id"]
            (row,) = [r for r in issued if r["id"] == label]
            if verify_receipt is not None:
                _require(verify_receipt(row, reply, call))
            elif label != "log":
                _require(mixed.coach_feedback.bound(row, reply, call))
            results[label] = (row, reply, call)
        _require(len(results) == len(self.schedule))
        return results


def run(
    program,
    count,
    policy,
    api,
    backend,
    batches,
    expected,
    *,
    reverse,
    verify_receipt=None,
    selector=None,
    before_completion=None,
    answer="done",
    final_reader=None,
    optional_read=None,
    expected_answer=None,
):
    planned = len(batches)
    _require(
        optional_read is None or (planned in (1, 2) and type(batches) is list and type(expected) is list)
    )
    scenario = _Envelope(count, policy, selector)
    scenario.answer = answer
    scenario.prepare(batches, expected, reverse)
    env = loop._load(program, type(api.structured_type(status="success").status))
    env.update(
        compact_if_necessary=lambda messages, **kw: loop._Exchange.compact(
            Box(arm="direct"), messages=messages
        ),
        _new_observer=scenario.factory,
    )

    def completion(*, messages, **options):
        if before_completion is not None:
            before_completion(scenario.guard, messages)
        if optional_read is not None and len(scenario.inputs) == planned:
            batch = optional_read(deepcopy(messages))
            if batch is not None:
                scenario.allow_final_read(batch)
        if final_reader is not None and len(scenario.inputs) == len(scenario.batches):
            # A deterministic terminal response may use only the visible transcript.
            scenario.answer = final_reader(deepcopy(messages))
            _require(type(scenario.answer) is str and scenario.answer.strip())
        return scenario.completion(messages=messages, **options)

    host = Box(
        max_steps=4 if optional_read is not None else max(3, len(batches) + 1),
        llm=Box(model="synthetic", completion=completion),
        _get_tools=lambda: [{"function": {"name": k}} for k in (mixed._LOG, mixed._JQ, mixed._TABLE)],
        _invoke_llm_tool_call=lambda **kw: scenario.worker(api, **kw),
        _emit_token_count=scenario.mark,
    )
    scenario.bind(env, host)

    def provider_log(**kwargs):
        if "input" in kwargs:
            scenario.model_outputs.append(kwargs["output"]["content"])

    def root_log(**kwargs):
        if "output" in kwargs:
            scenario.delivered.append(kwargs["output"])

    scenario.model_outputs = []
    scenario.delivered = []
    root, child = (loop._ignore, loop._ignore) if expected_answer is None else (root_log, provider_log)
    span = Box(log=root, start_span=lambda **kw: nullcontext(Box(log=child)))
    executor = api.invoke.__self__.tool_executor
    tools = pool._tools(api, backend)
    tools[mixed._LOG] = executor.get_tool_by_name(mixed._LOG)
    end = None
    with patch.object(executor, "get_tool_by_name", lambda name, **kw: tools[name]):
        for event in env["_call_stream"](host, loop._Stats(), trace_span=span, enable_tool_approval=True):
            _require(end is None)
            if event.event == "end":
                end = event.data
            else:
                scenario.record(event)
    _require(end is not None)
    return scenario, scenario.verify(end, verify_receipt, expected_answer)
