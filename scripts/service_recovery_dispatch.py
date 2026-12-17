"""End-to-end Service notes from the pinned unsigned loop with two simulated API pages."""

from __future__ import annotations

import os
from collections import Counter
from copy import deepcopy
from functools import partial
from importlib.metadata import version
from types import SimpleNamespace as Box

from scripts import decision_service_recovery as lab
from triage import decision_correction, holmes_io

stream = lab.stream
backend = lab.control
_require = lab._require
_SERVICES = ("frontend-external", "cartservice", "redis-cart")
_TIMEOUT = {"timeout_match", "timeout_difference", "selector_timeout", "target_timeout"}
_CASES = (
    "aligned",
    "different",
    "mixed",
    "partial_match",
    "partial_difference",
    "unknown",
    "empty",
    *sorted(_TIMEOUT),
)


def _inputs(name, mode):
    _require(mode in _CASES)
    prior = {"selector_timeout": "selector", "target_timeout": "service_target"}.get(mode, "aligned")
    initial = lab._fixture(name, prior)
    if mode == "empty":
        return initial, [[]]
    first = deepcopy(initial["endpointslices"][0])
    second = deepcopy(first)
    second[0]["metadata"]["name"] = name + "-second"
    second[0]["endpoints"][0]["addresses"] = ["192.0.2.2"]
    if mode in ("different", "partial_difference", "timeout_difference"):
        first[0]["ports"][0]["port"] += 1
    if mode in ("different", "mixed", "partial_match", "timeout_match"):
        second[0]["ports"][0]["port"] += 1
    if mode in ("partial_match", "partial_difference"):
        del second[0]["ports"][0]["name"]
    if mode == "unknown":
        for row in first + second:
            row["endpoints"][0]["conditions"] = {}
    return initial, [first, second]


def _retry(ctx, name, pages, params, failed):
    fixed = lab._fixed(name, "retry", True)
    _require(holmes_io._same_json(params, backend.queries._compact(fixed)))
    text, reads = backend.paged._capture(
        ctx.folder, ctx.template, fixed, backend._path(name, "endpointslices"), pages, fail_second=failed
    )
    _require(reads == len(pages))
    data = holmes_io.parse_object(text)
    if failed:
        _require(reads == 2 and data["total_items_processed"] == 1)
        _require(not data["results"] and data["matches_found"] == 0)
        _require(data["stderr"].endswith("synthetic read timeout"))
    else:
        _require(not data["stderr"] and not data["notes"])
        _require(holmes_io._same_json(data["results"], lab.trial._rows("slice", pages)))
        _require(data["total_items_processed"] == data["matches_found"] == sum(map(len, pages)))
    return text


def _observe(ctx, name, mode, reverse):
    fixture, pages = _inputs(name, mode)
    checks = []
    reads = []

    def invoke(label, params):
        reads.append(label)
        if label == "retry":
            return _retry(ctx, name, pages, params, mode in _TIMEOUT)
        return lab._reply(ctx, fixture, name, label, params, False)

    def inspect(guard, messages):
        checks.append(guard.service_check(messages, compacted=False))

    scenario, records = stream.case.run(
        ctx.program,
        ctx.count,
        "fields",
        ctx.api,
        invoke,
        lab._inputs(name, False),
        lab._inputs(name, True),
        reverse=reverse,
        selector=partial(decision_correction.FieldCorrection, policy="fields"),
        before_completion=inspect,
        final_reader=partial(lab._answer, name),
    )
    _require(len(records) == 3 and reads == scenario.schedule and not ctx.api.counts.errors)
    _require(len(checks) == 3 and checks[:2] == [None, None] and checks[-1])
    guard = scenario.guard
    _require(not guard.active and guard.service_check(scenario.history[:-1], compacted=False) is None)
    _require(guard.adopted["receipt"] == checks[-1]["receipt"])
    return checks[-1], holmes_io.parse_object(scenario.answer), records


def _score(name, mode, note, answer):
    _require(mode in _CASES)
    outcome = {
        "aligned": "ready_ports_match",
        "different": "slice_port_difference",
        "selector_timeout": "selector_difference",
        "target_timeout": "service_port_difference",
    }.get(mode, "review")
    receipt = "diagnostic" if mode in _TIMEOUT else "empty" if mode == "empty" else "nonempty"
    expected = {
        "version": 1,
        "through_turn": 2,
        "service": name,
        "trigger": 2,
        "checked": 3,
        "receipt": receipt,
        "state": outcome,
        "basis": [],
    }
    if mode in ("selector_timeout", "target_timeout"):
        expected["basis"] = [1]
    if mode == "mixed":
        expected.update(
            basis=[1, 3],
            reason="mixed_ready_ports",
            ready_ports={"members": 2, "matched": 1, "different": 1, "unresolved": 0},
        )
    elif receipt == "nonempty":
        expected["basis"] = [1, 3]
        expected["ready_ports"] = {
            "members": 0 if mode == "unknown" else 2,
            "matched": {"aligned": 2, "partial_match": 1}.get(mode, 0),
            "different": {"different": 2, "partial_difference": 1}.get(mode, 0),
            "unresolved": int(mode.startswith("partial_")),
        }
    _require(holmes_io._same_json(note, expected))
    _require(
        holmes_io._same_json(
            answer,
            {
                "configuration": "matched" if outcome == "ready_ports_match" else outcome,
                "service": name,
                "evidence": {"service": [1], "slice": [3] if receipt == "nonempty" else []},
            },
        )
    )
    counts = Counter(cases=1, requests=3, reads=3 if mode == "empty" else 4)
    counts[outcome] += 1
    counts[receipt] += 1
    return counts


def _compare(ctx, name, mode):
    prior = None
    for reverse in (False, True):
        note, answer, records = _observe(ctx, name, mode, reverse)
        counts = _score(name, mode, note, answer)
        if reverse:
            old, terminal, saved = prior
            stream.mixed._identical(note, old)
            stream.mixed._identical(answer, terminal)
            for label, record in records.items():
                stream.mixed._identical(record, saved[label])
        else:
            prior = note, answer, records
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
    totals = Counter()
    groups = {mode: Counter() for mode in _CASES}
    with backend.table._sandbox(jq, query_tools=True) as ctx.folder:
        for name in _SERVICES:
            for mode in _CASES:
                stats = _compare(ctx, name, mode)
                groups[mode].update(stats)
                totals.update(stats)
    return {
        "version": 1,
        "synthetic": True,
        "model_calls": 0,
        "holmes_commit": backend.upstream.SHA,
        "counter_source": stream.cache.SHA,
        "dependencies": stream.loop._VERSIONS,
        "jq_version": backend.endpoint_controls._VERSION,
        "services": len(_SERVICES),
        "schedules": ["issued", "reversed"],
        "per_schedule": totals,
        "per_mode": groups,
    }


def main(argv=None):
    lab._main(argv, reproduce, __doc__)


if __name__ == "__main__":
    main()
