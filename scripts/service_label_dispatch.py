"""Run an optional third tool round in the pinned unsigned loop on synthetic pages only."""

from __future__ import annotations

import json
import os
from collections import Counter
from functools import partial
from importlib.metadata import version
from types import SimpleNamespace as Box

from scripts import service_recovery_dispatch as paged
from triage import holmes_io, service_decision, service_label_stream, service_preview

lab = paged.lab
backend = paged.backend
stream = paged.stream
_require = lab._require
# Independent, hard-coded exercise. Never load a submitted expression or a stored tool request.
_BASE = ".items[] | {entries:[.endpoints[]? | {peers:.addresses,ready:.conditions.ready}],ports:[.ports[]? | {name,protocol,port}]}"
_LABELED = _BASE[:-1] + ',svc:.metadata.labels["kubernetes.io/service-name"]}'
_NEED = {
    "aligned": "matched",
    "different": "review_difference",
    "mixed": "conflict",
    "partial_match": "review_partial",
    "partial_difference": "review_partial",
    "unknown": "review_members",
    "empty": "slice",
    # Only the first page matches. A complete follow-up also sees the opposing port.
    "timeout_match": "conflict",
    "timeout_difference": "slice",
}
_ARMS = ("original", "label")


def _batch(name, label, enabled):
    _require(label in ("retry", "follow") and type(enabled) is bool)
    params = _fixed(name, label, enabled)
    return stream.mixed.addresses._assistant(stream.mixed._call(label, lab.trial._TOOL, params))


def _fixed(name, label, enabled):
    _require(label in ("retry", "follow"))
    args = backend._fixed(name, "endpointslices")
    if label == "retry":
        args["jq_expr"] = _LABELED if enabled else _BASE
    return args


def _extra(name, history):
    # Identical function and budget on both arms. Only this prefix can determine a third batch.
    plan = service_decision.preview(history, name, budget=1)
    _require(plan and plan.summary["mapping"] == "verified" and plan.summary["selector"] == "matches")
    if not plan.queries:
        return None
    (query,) = plan.queries
    _require(holmes_io._same_json(query, service_preview._request(name, "endpointslices")))
    _require(holmes_io._same_json(query["arguments"], _fixed(name, "follow", False)))
    return _batch(name, "follow", False)


def _answer(name, history):
    state = service_decision.preview(history, name, budget=0).summary
    evidence = {side: [pos["issued"] for pos in rows] for side, rows in state["evidence"].items()}
    return json.dumps({"need": state["need"], "service": name, "basis": evidence}, sort_keys=True)


def _slice(ctx, name, pages, label, params, enabled, failed):
    args = _fixed(name, label, enabled)
    _require(holmes_io._same_json(params, backend.queries._compact(args)))
    text, reads = backend.paged._capture(
        ctx.folder, ctx.template, args, backend._path(name, "endpointslices"), pages, fail_second=failed
    )
    _require(reads == len(pages))
    data = holmes_io.parse_object(text)
    if failed:
        _require(
            reads == 2
            and data["total_items_processed"] == 1
            and not data["results"]
            and data["matches_found"] == 0
        )
        _require(data["stderr"].endswith("synthetic read timeout"))
    else:
        rows = lab.trial._rows("slice", pages)
        if label == "retry":
            for row in rows:
                row["entries"] = [{"peers": m["addresses"], "ready": m["ready"]} for m in row.pop("members")]
                if not enabled:
                    del row["svc"]
        _require(not data["stderr"] and not data["notes"] and holmes_io._same_json(data["results"], rows))
        _require(data["total_items_processed"] == data["matches_found"] == len(rows))
    return text, reads


def _arm(ctx, name, mode, enabled, reverse):
    initial, pages = paged._inputs(name, mode)
    steps = []
    attempts = []

    def invoke(label, params):
        steps.append(label)
        if label in ("service", "address"):
            text = lab._reply(ctx, initial, name, label, params, False)
            attempts.append(1)  # _reply requires exactly one captured page.
            return text
        # In one control the outage clears before the extra read, in the other it persists.
        fail = mode == "timeout_difference" or (mode == "timeout_match" and label == "retry")
        text, reads = _slice(ctx, name, pages, label, params, enabled, fail)
        attempts.append(reads)
        return text

    first = lab._inputs(name, False)[0]
    scenario, records = stream.case.run(
        ctx.program,
        ctx.count,
        "observe",
        ctx.api,
        invoke,
        [first, _batch(name, "retry", False)],
        [first, _batch(name, "retry", enabled)],
        reverse=reverse,
        selector=partial(service_label_stream.ServiceLabelStream, enabled=enabled),
        optional_read=partial(_extra, name),
        final_reader=partial(_answer, name),
    )
    _require(steps == scenario.schedule and not ctx.api.counts.errors)
    _require(scenario.guard.label_turn == (2 if enabled else None))
    _require(scenario.guard.observed == len(steps) and scenario.guard.latest["state"] == "answer")
    answer = holmes_io.parse_object(scenario.answer)
    return answer, records, sum(attempts), len(scenario.inputs)


def _score(name, mode, enabled, answer, records, attempts, completions):
    follow = not enabled or mode in ("empty", "timeout_match", "timeout_difference")
    _require(set(records) == {"service", "address", "retry"} | ({"follow"} if follow else set()))
    _require(attempts == 2 + (1 + int(follow)) * (1 if mode == "empty" else 2))
    _require(completions == 3 + int(follow))
    need = _NEED[mode]
    basis = [] if need == "slice" else [4 if follow else 3]
    _require(
        holmes_io._same_json(answer, {"service": name, "need": need, "basis": {"service": [1], "slice": basis}})
    )
    totals = Counter(
        cases=1,
        requests=len(records),
        supplement=int(follow),
        pages=attempts,
        edits=int(enabled),
        completions=completions,
    )
    totals[need] += 1
    totals["reply_bytes"] = sum(len(reply["content"].encode()) for _, reply, _ in records.values())
    totals["argument_bytes"] = sum(len(req["function"]["arguments"].encode()) for req, _, _ in records.values())
    return totals


def _run(ctx, name, mode):
    prior = None
    counts = {}
    for reverse in (False, True):
        arms = {arm: _arm(ctx, name, mode, arm == "label", reverse) for arm in _ARMS}
        for label in ("service", "address", "follow"):
            if label in arms["label"][1]:
                stream.mixed._identical(arms["original"][1][label], arms["label"][1][label])
        for arm, (answer, records, attempts, completions) in arms.items():
            counts[arm] = _score(name, mode, arm == "label", answer, records, attempts, completions)
            if prior:
                stream.mixed._identical(prior[arm][0], answer)
                for label, rec in records.items():
                    stream.mixed._identical(prior[arm][1][label], rec)
        prior = arms
    return counts


def reproduce(source, jq, cache_source):
    _require(all(version(k) == v for k, v in stream.loop._VERSIONS.items()))
    _require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    ctx = Box(
        source=source,
        template=backend.queries._templates(source)["jq"],
        api=backend.coach_dispatch._dispatcher(source),
        count=stream.cache.load(cache_source),
        program=stream.loop._compile(source, True, shadow=True),
    )
    totals = {arm: Counter() for arm in _ARMS}
    groups = {mode: {arm: Counter() for arm in _ARMS} for mode in _NEED}
    with backend.table._sandbox(jq, query_tools=True) as ctx.folder:
        for name in paged._SERVICES:
            for mode in _NEED:
                for arm, stats in _run(ctx, name, mode).items():
                    groups[mode][arm].update(stats)
                    totals[arm].update(stats)
    return {
        "version": 1,
        "synthetic": True,
        "model_calls": 0,
        "holmes_commit": backend.upstream.SHA,
        "counter_source": stream.cache.SHA,
        "dependencies": stream.loop._VERSIONS,
        "jq_version": backend.endpoint_controls._VERSION,
        "services": len(paged._SERVICES),
        "schedules": ["issued", "reversed"],
        "per_schedule": totals,
        "per_mode": groups,
    }


def main(argv=None):
    lab._main(argv, reproduce, __doc__)


if __name__ == "__main__":
    main()
