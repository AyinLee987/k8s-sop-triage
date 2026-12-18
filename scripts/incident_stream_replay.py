"""Run the pinned Holmes loop over fixed SDK messages and archived visible tool replies.

The server, count values, tool schemas and receipt schedule are stand-ins.
No user tool code, Kubernetes, pricing service or network model is invoked.
Only whole-study counts may leave this process.
"""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from concurrent.futures import Future
from contextlib import nullcontext
from copy import deepcopy
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace as Box

from scripts import cart_stream_dispatch as loop
from scripts import redecision as trial
from triage import holmes_io, incident_observer, incident_revision, log_precision
from triage.redecision import require


def _plain(message):
    return {k: v for k, v in message.items() if k != "token_count"}


class _Scheduled:
    """Hold all synthetic receipts until the pinned caller requests them."""

    def __init__(self, *, max_workers):
        require(max_workers == 16)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def submit(self, fn, **kw):
        future = Future()
        future.set_result(fn(**kw))
        return future


class _Observed(incident_observer.IncidentObserver):
    def choose(self, history, message, *, compacted, tools):
        selected = super().choose(history, message, compacted=compacted, tools=tools)
        require(selected is message and self.latest and self.position is None)
        packet = self.packet(
            history, message, prompt=history[1]["content"], compacted=compacted
        )
        if message.tool_calls:
            require(self.latest["state"] == "tools" and packet is None)
        else:
            require(self.latest["state"] == "answer")
            self.final = packet
            self.proposed = False
            if packet and self.decision is not None:
                answer = self.decision
                require(answer.keys() == {"binding", "choice"})
                require(answer["binding"] == packet["binding"])
                require(answer["choice"] in ("keep", "uncertain", "separate"))
                options = {"prompt": history[1]["content"], "compacted": compacted}
                result = self.proposal(history, message, answer, **options)
                require((result is not None) == (answer["choice"] == "separate"))
                require(self.proposal(history, message, answer, **options) is None)
                self.proposed = result is not None
        return selected


class _Replay:
    def __init__(self, history, archive, decision=None):
        self.history = history
        self.decision = decision
        self.observer = None
        self.requests, self.replies = holmes_io.completed_tools(history)
        self.order = {key: i for i, key in enumerate(self.replies)}
        self.status = {a["tool_call_id"]: a["result"]["status"] for a in archive}
        require(
            len(self.status) == len(archive)
            and self.requests.keys() == self.status.keys()
        )
        require(set(self.status.values()) <= {"success", "no_data", "error"})
        self.receipts = []
        self.issued = []
        self.calls = 0
        self.reordered = 0

    def _capture(self, *args, **kwargs):
        require(self.observer is None)
        self.observer = _Observed(*args, **kwargs)
        self.observer.decision = self.decision
        return self.observer

    def _complete(self, *, messages, stream, **kwargs):
        require(not stream and self.history[len(messages)]["role"] == "assistant")
        require(holmes_io._same_json(messages, self.history[: len(messages)]))
        self.calls += 1
        return loop._response(_plain(self.history[len(messages)]), False)

    def _count(self, messages, *_):
        # The archive contains per-message token caches from the original
        # investigation. Copy only these integers after matching the wire data.
        require(len(messages) <= len(self.history))
        for i in range(len(messages) - 1, -1, -1):
            row = messages[i]
            if "token_count" in row:
                break
            original = self.history[i]
            require(holmes_io._same_json(row, _plain(original)))
            require(holmes_io.valid_counter(original["token_count"]))
            row["token_count"] = original["token_count"]
        return Box(event="count")

    def _invoke(self, *, tool_to_call, **kwargs):
        key = tool_to_call.id
        require(
            holmes_io._same_json(
                tool_to_call.model_dump(**loop.dispatch_response._WIRE),
                self.requests[key],
            )
        )
        return Box(
            result=Box(status=self.status[key]),
            tool_call_id=key,
            to_llm_message=lambda: _plain(self.replies[key]),
            to_client_dict=lambda: {"tool_call_id": key, "status": self.status[key]},
        )

    def _arrivals(self, futures):
        ordered = sorted(futures, key=lambda f: self.order[f.result().tool_call_id])
        self.reordered += ordered != futures
        return ordered

    def drive(self, program):
        status = Box(
            APPROVAL_REQUIRED="approval_required", FRONTEND_PAUSE="frontend_pause"
        )
        env = loop._load(program, status)
        env["StreamEvents"].AI_MESSAGE = "analysis"
        env.update(
            _new_observer=self._capture,
            concurrent=Box(
                futures=Box(ThreadPoolExecutor=_Scheduled, as_completed=self._arrivals)
            ),
            compact_if_necessary=lambda **kw: Box(
                messages=kw["messages"],
                metadata={},
                events=[],
                compaction_usage=None,
                conversation_history_compacted=False,
            ),
        )
        rounds = sum(m["role"] == "assistant" for m in self.history)
        host = Box(
            max_steps=rounds + 1,
            llm=Box(model="archive", completion=self._complete),
            _get_tools=lambda: [
                {"function": {"name": name}}
                for name in sorted(trial.trajectory_cost.TOOLS)
            ],
            _invoke_llm_tool_call=self._invoke,
            _emit_token_count=self._count,
        )
        host._resolve_orphaned_tool_calls = env["_resolve_orphaned_tool_calls"].__get__(
            host
        )
        span = Box(
            log=loop._ignore, start_span=lambda **kw: nullcontext(Box(log=loop._ignore))
        )
        final = None
        for event in env["_call_stream"](
            host,
            loop._Stats(),
            msgs=deepcopy(self.history[:2]),
            trace_span=span,
            enable_tool_approval=True,
        ):
            require(final is None)
            if event.event == "start":
                self.issued.append(event.data["id"])
            elif event.event == "result":
                self.receipts.append(event.data["tool_call_id"])
            elif event.event == "end":
                final = event.data
            else:
                require(event.event in ("analysis", "count"))
        require(final and final["num_llm_calls"] == self.calls == rounds)
        require(holmes_io._same_json(final["messages"], self.history))
        require(final["content"] == self.history[-1]["content"])
        require(
            self.issued == list(self.requests) and self.receipts == list(self.replies)
        )
        counts = Counter(
            runs=1,
            batches=rounds - 1,
            tool_replies=len(self.receipts),
            reordered_batches=self.reordered,
        )
        counts.update(self.status.values())
        return counts


def reproduce(source, decision=None):
    require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    require(all(version(k) == v for k, v in loop._VERSIONS.items()))
    plain = loop._compile(source, False)
    observed = loop._compile(source, True, shadow=True)
    totals = Counter()
    packets = proposals = 0
    for _, history, archive in trial.histories():
        before = _Replay(history, archive)
        after = _Replay(history, archive, decision)
        counts = before.drive(plain)
        require(before.observer is None and after.drive(observed) == counts)
        require(after.observer.observed == after.calls)
        direct = incident_revision.prepare(
            history[:-1],
            _plain(history[-1]),
            prompt=history[1]["content"],
            compacted=False,
        )
        require(holmes_io._same_json(after.observer.final, direct))
        if direct:
            packets += 1
        proposals += after.observer.proposed
        totals.update(counts)
    require(totals["runs"] == len(trial.trajectory_cost.FILES))
    require(decision is None or packets == 1)
    return {
        "holmes_ref": log_precision.SHA,
        "dependencies": loop._VERSIONS,
        "live_model_calls": 0,
        "live_tool_calls": 0,
        "same_per_arm": totals,
        "matching_packets": packets,
        "reviewed": packets if decision is not None else 0,
        "proposals": proposals,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--decision", type=Path)
    args = parser.parse_args(argv)
    try:
        decision = trial._read(args.decision) if args.decision else None
        result = reproduce(args.source, decision)
    except Exception:  # noqa: BLE001 - SDK exceptions may include the raw message
        parser.exit(2, "Could not reproduce the archived stream.\n")
    print(json.dumps(result, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
