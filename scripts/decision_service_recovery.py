"""Two tool rounds in the pinned Holmes loop, followed by one deterministic Service decision.

All arguments, snapshots and expected replies are synthetic. No archived query,
cluster, hosted model or change to the installed agent is involved.
"""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from functools import partial
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace as Box

from scripts import dispatch_stream_controls as stream
from scripts import service_window_dispatch as window
from triage import decision_correction, holmes_io, service_decision

control = window.controls
trial = window.trial
_require = stream._require
_FIRST = '.items[] | {svc:.metadata.labels["kubernetes.io/service-name"],members:[.endpoints[]? | {hosts:[.addresses[]?.ip],ready:.conditions.ready}],ports:[.ports[]? | {name,protocol,port}]}'
_RETRY = _FIRST.replace("hosts:", "addresses:")
_REPAIRED = _RETRY.replace(".ip]", "]")
_DIAGNOSTIC = 'jq expression failed. jq: error (at <stdin>:1): Cannot index string with string "ip"'
_ARMS = ("observe", "fields")
_MODES = (
    "aligned",
    "selector",
    "service_target",
    "slice_port",
    "unknown_ready",
    "unknown_wrong_port",
    "unready_wrong_port",
)


def _fixture(name, mode):
    _require(mode in _MODES)
    if mode in ("unknown_wrong_port", "unready_wrong_port"):
        pages = window._snapshot(name, "slice_port")
        pages["endpointslices"][0][0]["endpoints"][0]["conditions"] = (
            {} if mode == "unknown_wrong_port" else {"ready": False}
        )
        return pages
    return window._snapshot(name, mode)


def _fixed(name, label, adopt):
    _require(label in ("service", "address", "retry") and type(adopt) is bool)
    if label == "service":
        return control._fixed(name, "services")
    args = control._fixed(name, "endpointslices")
    args["jq_expr"] = _FIRST if label == "address" else _REPAIRED if adopt else _RETRY
    return args


def _inputs(name, adopt):
    def row(label):
        return stream.mixed._call(label, trial._TOOL, _fixed(name, label, adopt))

    turn = stream.mixed.addresses._assistant
    return [turn(row("service"), row("address")), turn(row("retry"))]


def _reply(ctx, fixture, name, label, params, adopt):
    fixed = _fixed(name, label, adopt)
    _require(holmes_io._same_json(params, control.queries._compact(fixed)))
    # Only the local constant enters the shell harness, never the supplied arguments.
    kind = fixed["kind"]
    pages = fixture[kind]
    text, reads = control.paged._capture(ctx.folder, ctx.template, fixed, control._path(name, kind), pages)
    _require(reads == len(pages) == 1)
    data = holmes_io.parse_object(text)
    if label == "address" or (label == "retry" and not adopt):
        _require(not data["results"] and data["stderr"] == _DIAGNOSTIC)
    else:
        rows = trial._rows("service" if label == "service" else "slice", pages)
        _require(not data["stderr"] and not data["notes"])
        _require(data["matches_found"] == data["total_items_processed"] == 1)
        _require(holmes_io._same_json(data["results"], rows))
    return text


def _answer(name, messages):
    """One reader for both arms. No scenario, policy, guard, oracle or archived reply."""
    plan = service_decision.preview(messages, name, budget=0)
    _require(plan and not plan.queries)
    state = plan.summary
    evidence = {side: [entry["issued"] for entry in rows] for side, rows in state["evidence"].items()}
    return json.dumps(
        {"service": name, "configuration": trial._outcome(state), "evidence": evidence}, sort_keys=True
    )


def _arm(ctx, name, fixture, reverse, policy):
    _require(policy in _ARMS)
    adopt = policy == "fields"
    before = _inputs(name, False)
    expected = _inputs(name, adopt)
    observations = []
    reads = []

    def backend(label, params):
        reads.append(label)
        return _reply(ctx, fixture, name, label, params, adopt)

    def check(guard, messages):
        note = guard.paired_issues(messages, compacted=False)
        observations.append(note)
        if len(observations) == 2:
            # The fixed experiment requires this error before the retry is offered.
            _require(
                note
                and note["through_turn"] == 1
                and note["matches"]
                == [{"issued": 2, "position": 2, "tool": "jq", "diagnostic": "jq_index", "support": "specific"}]
            )

    api = control.coach_dispatch._dispatcher(ctx.source)
    envelope, records = stream.case.run(
        ctx.program,
        ctx.count,
        policy,
        api,
        backend,
        before,
        expected,
        reverse=reverse,
        selector=partial(decision_correction.FieldCorrection, policy="fields" if adopt else None),
        before_completion=check,
        final_reader=partial(_answer, name),
    )
    _require(len(observations) == 3 and observations[0] is None)
    _require(len(records) == 3 and reads == envelope.schedule and not api.counts.errors)
    _require(holmes_io._same_json(before, _inputs(name, False)))
    guard = envelope.guard
    _require(guard.observed == 3 and guard.latest["state"] == "answer")
    if adopt:
        _require(
            guard.adopted
            == {"turn": 2, "issued": 3, "position": 1, "kind": "address_field", "receipt": "nonempty"}
        )
        _require(observations[-1] is None)
    else:
        _require(guard.adopted is None and observations[-1]["matches"][0]["issued"] == 3)
    answer = holmes_io.parse_object(envelope.answer)
    _require(answer["service"] == name and envelope.history[-1]["content"] == envelope.answer)
    return answer, records


def _expected(mode, adopt):
    _require(mode in _MODES and type(adopt) is bool)
    if mode in ("selector", "service_target"):
        return window._truth(mode)
    if adopt and mode in ("aligned", "slice_port"):
        return window._truth(mode)
    return "review"


def _check(name, mode, results):
    """Open the scenario key only after both terminal messages have been produced."""
    _require(set(results) == set(_ARMS))
    for label in ("service", "address"):
        stream.mixed._identical(results["observe"][1][label], results["fields"][1][label])
    metrics = {}
    for policy, (answer, records) in results.items():
        adopt = policy == "fields"
        _require(set(records) == {"service", "address", "retry"})
        outcome = _expected(mode, adopt)
        evidence = {"service": [1], "slice": [3] if adopt else []}
        _require(
            holmes_io._same_json(answer, {"service": name, "configuration": outcome, "evidence": evidence})
        )
        counts = Counter(cases=1, requests=len(records), page_reads=len(records), edits=int(adopt))
        counts[outcome] += 1
        counts["argument_bytes"] = sum(len(r["function"]["arguments"].encode()) for r, _, _ in records.values())
        counts["reply_bytes"] = sum(len(reply["content"].encode()) for _, reply, _ in records.values())
        metrics[policy] = counts
    return metrics


def _run(ctx, names):
    totals = {policy: Counter() for policy in _ARMS}
    profiles = {}
    for mode in _MODES:
        for name in names:
            fixture = _fixture(name, mode)
            previous = None
            for reverse in (False, True):
                results = {p: _arm(ctx, name, fixture, reverse, p) for p in _ARMS}
                counts = _check(name, mode, results)
                _require(holmes_io._same_json(fixture, _fixture(name, mode)))
                if reverse:
                    for policy, (answer, records) in results.items():
                        old, prior = previous[policy]
                        stream.mixed._identical(answer, old)
                        for label, record in records.items():
                            stream.mixed._identical(prior[label], record)
                    continue
                previous = results
                profile = profiles.setdefault(mode, {p: Counter() for p in _ARMS})
                for policy, values in counts.items():
                    totals[policy].update(values)
                    profile[policy].update(values)
    _require(all(row["cases"] == len(names) * len(_MODES) for row in totals.values()))
    return {
        "services": len(names),
        "schedules": ["issued", "reversed"],
        "per_schedule": totals,
        "by_mode_per_schedule": profiles,
    }


def reproduce(source, jq, cache_source):
    _require(all(version(k) == v for k, v in stream.loop._VERSIONS.items()))
    _require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    ctx = Box(
        source=source,
        template=control.queries._templates(source)["jq"],
        count=stream.cache.load(cache_source),
        program=stream.loop._compile(source, True, shadow=True),
    )
    with control.table._sandbox(jq, query_tools=True) as ctx.folder:
        report = _run(ctx, tuple(control._PORTS))
    return {
        "version": 1,
        "synthetic": True,
        "model_calls": 0,
        "holmes_commit": control.upstream.SHA,
        "counter_source": stream.cache.SHA,
        "dependencies": stream.loop._VERSIONS,
        "jq_version": control.endpoint_controls._VERSION,
        **report,
    }


def _main(argv, run, description):
    parser = argparse.ArgumentParser(description=description, allow_abbrev=False)
    for key in ("source", "jq", "cache-source", "out"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        _require(not args.out.exists() and not args.out.is_symlink())
        result = run(args.source, args.jq, args.cache_source)
        with args.out.open("x", encoding="utf8", newline="\n") as f:
            f.write(json.dumps(result, allow_nan=False, sort_keys=True, indent=2) + "\n")
    except Exception:  # noqa: BLE001 - keep upstream error details local
        parser.exit(2, "Could not verify the paired Service configuration outcomes.\n")
    print(json.dumps(result["per_schedule"], sort_keys=True))


def main(argv=None):
    _main(argv, reproduce, __doc__)


if __name__ == "__main__":
    main()
