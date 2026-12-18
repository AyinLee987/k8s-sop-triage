"""Pass synthetic model copies through the digest-pinned history append and thread pool."""

from __future__ import annotations

import argparse
import json
import sys
from contextlib import nullcontext
from pathlib import Path
from threading import Event
from types import SimpleNamespace

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import coach_dispatch, endpoint_controls
from scripts import dispatch_draft_controls as mixed
from scripts import dispatch_order_controls as ordered
from triage import (
    coach_feedback,
    dispatch_response,
    holmes_io,
    log_precision,
    query_review,
)


def _require(ok):
    if not ok:
        raise ValueError("unexpected synthetic pool result")


def _model(data):
    from experiments.dispatch.response_models import Message

    class SyntheticResponse(Message):
        content: str | None = None

    return SyntheticResponse(**data)


def _check_worker(worker, message, response):
    """Require the exact issued object and its already-recorded byte string at the same index."""
    (index,) = [i for i, req in enumerate(message["tool_calls"]) if req["id"] == worker.id]
    row = message["tool_calls"][index]
    _require(worker is response.tool_calls[index])
    _require(worker.type == row["type"] == "function")
    _require(worker.function.name == row["function"]["name"])
    _require(worker.function.arguments == row["function"]["arguments"])


def _tools(api, backend):
    result = {}

    def invoke(params, context):
        _require(context.tool_name in query_review.TOOLS)
        data = backend(context.tool_call_id, params)
        return api.structured_type(status="success", params=params, data=data)

    for name, kind in query_review.TOOLS.items():
        tool = api.tool_type(
            name=name,
            parameters={
                k: {"type": "string", "required": k in {"kind", query_review._FIELD[kind]}}
                for k in mixed.queries._params(kind)
            },
            get_parameterized_one_liner=lambda _: "",
        )
        tool._invoke = invoke
        result[name] = tool
    return result


class _Pool:
    def __init__(self, drive, *, reverse, adopt, projections_only):
        self.drive = drive
        self.reverse = reverse
        self.adopt = adopt
        self.projections_only = projections_only
        self.messages = []
        self.archive = []
        self.checked = []

    def _choose(self, initial, expected):
        draft = dispatch_response.prepare(self.messages, initial, projections_only=self.projections_only)
        if not self.messages:
            _require(draft.state == "unchanged" and draft.message is None)
        else:
            kind = holmes_io.parse_object(initial.tool_calls[3].function.arguments)["kind"]
            positions = mixed._positions(kind, self.projections_only)
            _require(draft.state == "ready" and draft.positions == positions)
        selected = draft.message if self.messages and self.adopt else initial
        _require(holmes_io._same_json(selected.model_dump(**dispatch_response._WIRE), expected))
        return selected

    def send(self, api, original, expected, history, backend):
        initial = _model(original)
        before = initial.model_dump()
        response = self._choose(initial, expected)
        records = {r["id"]: r for r in expected["tool_calls"]}
        labels = list(records)
        if self.reverse:
            labels.reverse()
        gates = {k: Event() for k in labels}
        gates[labels[0]].set()
        span = SimpleNamespace(start_span=lambda **kw: nullcontext(SimpleNamespace(log=lambda **k: None)))
        executor = api.invoke.__self__.tool_executor
        initial_lookup = executor.get_tool_by_name
        simulated = _tools(api, backend)
        previous = len(history)
        start = len(self.messages)

        def lookup(name, **kwargs):
            if name == mixed._LOG:
                return initial_lookup(name, **kwargs)
            return simulated[name]

        def worker(tool_to_call, previous_tool_calls, **kwargs):
            label = tool_to_call.id
            _require(gates[label].wait(timeout=15))
            _require(previous_tool_calls is history and len(history) == previous + labels.index(label))
            _require(holmes_io._same_json(self.messages[start], expected))
            _check_worker(tool_to_call, self.messages[start], response)
            self.checked.append(label)
            return api.invoke(tool_to_call, previous_tool_calls, **kwargs)

        stub = SimpleNamespace(
            _invoke_llm_tool_call=worker,
            _emit_token_count=lambda *_: SimpleNamespace(event="count"),
        )
        replies, starts = [], []
        executor.get_tool_by_name = lookup
        try:
            for event in self.drive(stub, response, self.messages, history, self.archive, span):
                if event.event == "start":
                    starts.append(event.data["id"])
                elif event.event == "result":
                    label = labels[len(replies)]
                    row = event.data
                    _require(row is self.archive[-1] and row is history[-1] and row["tool_call_id"] == label)
                    reply = self.messages[-1]
                    _require(
                        reply["tool_call_id"] == label and reply["name"] == records[label]["function"]["name"]
                    )
                    if row["tool_name"] != mixed._LOG:
                        _require(coach_feedback.bound(records[label], reply, row))
                    replies.append(reply)
                    if len(replies) < len(labels):
                        gates[labels[len(replies)]].set()
                else:
                    _require(event.event == "count")
        finally:
            executor.get_tool_by_name = initial_lookup
        _require(starts == list(records) and self.checked[previous:] == labels)
        _require(len(replies) == len(labels) and len(self.messages) == start + 1 + len(labels))
        _require(holmes_io._same_json(initial.model_dump(), before))
        _require(holmes_io._same_json(response.model_dump(**dispatch_response._WIRE), expected))
        _require(holmes_io._same_json(self.messages[start], expected))
        return replies

    def capture(self):
        """Canonicalize order only for comparing the two fully completed experiments."""
        _require(len(self.messages) == 8 and len(self.archive) == 6)
        replies = {m["tool_call_id"]: m for m in self.messages if m["role"] == "tool"}
        history = {c["tool_call_id"]: c for c in self.archive}
        issued = [m for m in self.messages if m["role"] == "assistant"]
        ids = [r["id"] for m in issued for r in m["tool_calls"]]
        _require(len(issued) == 2 and len(ids) == len(set(ids)) == len(replies) == len(history) == 6)
        order = [k for group in (ids[:2], ids[2:]) for k in (group[::-1] if self.reverse else group)]
        _require(self.checked == list(replies) == list(history) == order)
        return issued, [(history[i], replies[i]) for i in ids]


def reproduce(source, jq, printer):
    items = mixed.tables._load(printer)
    template = mixed.tables.table._template(source)
    api = coach_dispatch._dispatcher(source)
    drive = ordered._compile(source, type(api.structured_type(status="success").status))
    receipts = {}
    comparisons = []
    with endpoint_controls._verified_jq(jq) as run, mixed.tables.table._sandbox(jq) as folder:
        for reverse in (False, True):

            def arm(
                source, folder, template, run, group, *, adopt, projections_only=False, backwards=reverse
            ):
                pool = _Pool(drive, reverse=backwards, adopt=adopt, projections_only=projections_only)
                outcome = mixed._arm(
                    source,
                    folder,
                    template,
                    run,
                    group,
                    adopt=adopt,
                    projections_only=projections_only,
                    pool=pool,
                )
                key = (group[0]["case"], adopt, projections_only)
                observed = pool.capture()
                if backwards:
                    mixed._identical(receipts.pop(key), observed)
                else:
                    _require(key not in receipts)
                    receipts[key] = observed
                return outcome

            comparisons.append(
                mixed._study(source, folder, template, run, items, compare_projections=True, arm=arm)
            )
    _require(not receipts and comparisons[0] == comparisons[1])
    total = sum(comparisons[0][k]["requests"] for k in ("original", "adopted", "projections_only"))
    _require(total == 72)
    return {
        "version": 1,
        "synthetic": True,
        "model_calls": 0,
        "holmes_commit": log_precision.SHA,
        "jq_version": endpoint_controls._VERSION,
        "printer_sha256": mixed.tables._DIGEST,
        "schedules": ["issued", "reversed"],
        "worker_matches": total * len(comparisons),
        "paired_receipts": total,
        "per_schedule": comparisons[0],
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for key in ("source", "jq", "printer", "out"):
        cli.add_argument("--" + key, type=Path, required=True)
    args = cli.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        cli.error("choose a new output path")
    try:
        result = reproduce(args.source, args.jq, args.printer)
        text = json.dumps(result, indent=2, allow_nan=False)
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(text + "\n")
    except Exception:  # noqa: BLE001 - upstream exceptions may contain tool arguments
        cli.exit(2, "Could not verify the synthetic pool experiment.\n")
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
