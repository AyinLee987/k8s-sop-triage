"""Sequential pinned Holmes calls over one freshly bound synthetic GetQuote capture.

The caller owns the fresh envelope and authorizes the visible request in
read(request, page). Anonymous frontend lines alone cannot establish linkage.
No file, external tool, model or network interface is exposed here.
"""

from __future__ import annotations

import json
from contextlib import nullcontext
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch

from experiments.business import cart_filter
from scripts import coach_dispatch
from scripts import log_arguments_repro as upstream
from scripts import log_retained_repro as retained
from triage import holmes_io, log_retry, query_arguments, tool_evidence, turn_replay
from triage.log_preview import split_output

TOOL = "local_quote_probe"
_PAGES = ("entry", "returns", "client", "all")


def _require(ok):
    if not ok:
        raise ValueError("inconsistent synthetic quote dispatch")


def _compact(obj):
    _require(type(obj) is dict)
    text = json.dumps(obj, separators=(",", ":"), allow_nan=False)
    _require(holmes_io._same_json(obj, holmes_io.parse_object(text)))
    return text


def _verified(request, params, receipt, reply, outputs, blocked):
    name = request["function"]["name"]
    _require(reply["role"] == "tool" and reply["name"] == name)
    _require(query_arguments.receipt_consistent(receipt, request, reply))
    result = receipt["result"]
    _require(holmes_io._same_json(params, result["params"]))
    if blocked:
        # A successful text response can render the same refusal. Check both
        # channels and require that no synthetic backend was entered.
        error = log_retry.REPEAT_TEXT
        _require(not outputs and result["status"] == "error" and result["error"] == error)
        _require(result.get("data") in (None, ""))
        _require(all(tool_evidence.agrees_with_error(e, error) for e in (receipt, result, reply)))
        issue, body = tool_evidence.unpack(reply["content"], params, request["id"], name, require_echo=True)
        _require(not issue and body == error + ":\n\n")
        return None

    _require(len(outputs) == 1 and result["status"] == "success")
    _require(tool_evidence.result_problem(receipt, params, message=reply) is None)
    state, body = turn_replay.visible_body(params, reply, name)
    _require(state == "verified" and body == result["data"] == outputs[0])
    return holmes_io.parse_object(body) if name == TOOL else None


class Session:
    """One frontend page followed by zero or more local reads, with a private guard history."""

    def __init__(self, api, logs, lines):
        _require(type(lines) is list and len(lines) in (18, 19))
        _require(all(type(line) is str and line.splitlines() == [line] for line in lines))
        self._api = api
        self._logs = logs
        self._lines = tuple(lines)
        self.history = []
        self.messages = []
        self.reads = 0

    def _render(self, args):
        order = tuple(range(len(self._lines)))
        wire = cart_filter._wire(self._lines, order)
        batch = retained._parse(self._logs, wire, cart_filter._POD)
        before = retained._fields(batch)
        eligible = tuple(
            i
            for i, line in enumerate(self._lines)
            if holmes_io.parse_object(line)["message"] in ("request error", "request complete")
        )
        sent, text, shown = cart_filter._render_checked(self._logs, batch, order, args, eligible)
        _require(holmes_io._same_json(sent, args) and retained._fields(batch) == before)
        _require(
            tuple(shown) == eligible
            and split_output(text)[0].splitlines() == [self._lines[i] for i in eligible]
        )
        return text

    def frontend(self):
        _require(not self.history and not self.messages and not self.reads)
        args = {**cart_filter._ARGS, "filter": cart_filter._QUERIES["both_events"], "limit": 60}
        self._dispatch(log_retry.TOOL, args, self._render, False)

    def probe(self, params, read, *, blocked=False):
        _require(self.history and self.history[0]["tool_name"] == log_retry.TOOL)
        _require(type(params) is dict and params.keys() == {"request", "page"})
        _require(type(params["request"]) is str and params["request"].strip())
        _require(type(params["page"]) is str and params["page"] in _PAGES)
        _require(type(blocked) is bool and callable(read))
        if blocked:
            _require(
                any(
                    c["tool_name"] == TOOL
                    and c["result"]["status"] == "success"
                    and holmes_io._same_json(params, c["result"]["params"])
                    for c in self.history
                )
            )

        def project(args):
            return _compact(read(args["request"], args["page"]))

        return self._dispatch(TOOL, params.copy(), project, blocked)

    def _dispatch(self, name, params, backend, blocked):
        api = self._api
        cid = f"q{len(self.history) + 1}"
        request = {"id": cid, "function": {"name": name, "arguments": _compact(params)}}
        worker = coach_dispatch._worker(request)
        prior, reads = deepcopy(self.history), self.reads
        outputs = []
        reached = []

        def fetch(given):
            reached.append(cid)
            _require(not blocked and self.reads == reads and holmes_io._same_json(given, params))
            self.reads += 1
            text = backend(given)
            outputs.append(text)
            return api.structured_type(status="success", params=given, data=text, return_code=0)

        def invoke(params, context):
            _require(context.tool_name == name and context.tool_call_id == cid)
            return fetch(params)

        # Keep Tool.invoke, schema conversion and duplicate handling intact.
        # Restore the shared executor even on exceptions or refused calls.
        span = SimpleNamespace(start_span=lambda **kw: nullcontext(SimpleNamespace(log=upstream._ignore)))
        with getattr(api, "lock", nullcontext()):
            executor = api.invoke.__self__.tool_executor
            if name == TOOL:
                tool = api.tool_type(
                    name=TOOL,
                    parameters={k: {"type": "string", "required": True} for k in params},
                    get_parameterized_one_liner=lambda _: "",
                )
                tool._invoke = invoke

                def lookup(name=None, *, tool_name=None, user_id=None):
                    # The pinned dispatcher forwards its optional user scope.
                    _require(user_id is None)
                    _require((name, tool_name) in ((TOOL, None), (None, TOOL)))
                    return tool

                hook = patch.object(executor, "get_tool_by_name", lookup)
            else:
                tool = executor.get_tool_by_name(log_retry.TOOL)
                hook = patch.object(tool._toolset, "fetch_pod_logs", lambda params: fetch(params.model_dump()))
            with hook:
                call = api.invoke(worker, prior, trace_span=span)

        receipt, reply = deepcopy(call.to_client_dict()), deepcopy(call.to_llm_message())
        _require(reached == ([] if blocked else [cid]) and self.reads == reads + int(not blocked))
        _require(holmes_io._same_json(self.history, prior))
        _require(worker.id == cid and vars(worker.function) == request["function"])
        value = _verified(request, params, receipt, reply, outputs, blocked)
        self.history.append(receipt)
        self.messages.extend([{"role": "assistant", "tool_calls": [request]}, reply])
        return value
