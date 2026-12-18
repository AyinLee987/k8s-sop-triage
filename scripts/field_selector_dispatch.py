"""Fixed Holmes loop and jq against two pages of synthetic EndpointSlice addresses."""

from __future__ import annotations

import os
from collections import Counter
from functools import partial
from importlib.metadata import version
from itertools import product
from types import SimpleNamespace as Box

from scripts import decision_service_recovery as lab
from triage import decision_correction, holmes_io

backend = lab.control
stream = lab.stream
_require = lab._require
_RESOURCE = "endpointslices"
_SERVICES = ("paymentservice", "redis-cart", "frontend-external")
_MODES = ("one", "two", "timeout", "conflict")
_KINDS = ("equality", "literal")
_FIELD = '.metadata.labels["kubernetes.io/service-name"]'


def _fixed(name, mode, kind, wrapped, call, adopt):
    _require(name in _SERVICES and mode in _MODES and kind in _KINDS)
    _require(type(wrapped) is bool and type(adopt) is bool and call in ("first", "retry"))
    selected = "shippingservice" if mode == "conflict" else name
    predicate = f'{_FIELD}=="{selected}"' if kind == "equality" else f'{_FIELD} | test("^{selected}$")'
    key = "hosts" if call == "first" else "peers"
    suffix = "" if adopt and call == "retry" else ".ip"
    expr = f".items[] | select({predicate}) | {{{key}:[.endpoints[]?.addresses[]?{suffix}]}}"
    return {**backend._fixed(name, _RESOURCE), "jq_expr": "[" + expr + "]" if wrapped else expr}


def _inputs(spec, adopt):
    def batch(label):
        req = stream.mixed._call(label, lab.trial._TOOL, _fixed(*spec, label, adopt))
        return stream.mixed.addresses._assistant(req)

    return [batch("first"), batch("retry")]


def _verify(data, reads, mode, wrapped, call):
    _require(data["notes"] == [] and isinstance(data["stderr"], (str, type(None))))
    total = data["total_items_processed"]
    rows = data["results"]
    _require(type(reads) is int and type(total) is int and type(rows) is list)
    _require(type(data["matches_found"]) is int and data["matches_found"] == len(rows))
    if mode == "conflict":
        _require(reads == total == 2 and not data["stderr"] and rows == ([[], []] if wrapped else []))
        return "filtered"
    if call == "first":
        _require(reads == 1 and not total and not rows and data["stderr"] == lab._DIAGNOSTIC)
        return "index"
    if mode == "timeout":
        _require(reads == 2 and total == 1 and not rows and data["stderr"].endswith("synthetic read timeout"))
        return "timeout"
    expected = [{"peers": [f"192.0.2.{i + 1}"]} for i in range(1 if mode == "one" else 2)]
    _require(reads == total == len(expected) and not data["stderr"])
    _require(holmes_io._same_json(rows, [[r] for r in expected] if wrapped else expected))
    return "addresses"


def _run(ctx, spec):
    name, mode, _, wrapped = spec
    adopt = mode != "conflict"
    pages = backend._fixtures(name, "aligned" if mode == "one" else "second_page")[_RESOURCE]
    counts = Counter(cases=1)

    def invoke(label, params):
        # The tool receives a new local constant, never a value from a saved
        # message or the caller, even if the parameter check succeeds.
        fixed = _fixed(*spec, label, adopt)
        _require(holmes_io._same_json(params, backend.queries._compact(fixed)))
        text, reads = backend.paged._capture(
            ctx.folder,
            ctx.template,
            fixed,
            backend._path(name, _RESOURCE),
            pages,
            fail_second=mode == "timeout" and label == "retry",
        )
        counts["reads"] += reads
        counts[_verify(holmes_io.parse_object(text), reads, mode, wrapped, label)] += 1
        return text

    envelope, records = stream.case.run(
        ctx.program,
        ctx.count,
        "fields",
        ctx.api,
        invoke,
        _inputs(spec, False),
        _inputs(spec, adopt),
        reverse=False,
        selector=partial(decision_correction.FieldCorrection, policy="fields"),
    )
    guard = envelope.guard
    _require(len(records) == 2 and not guard.active and not ctx.api.counts.errors)
    counts["requests"] += len(records)
    if not adopt:
        _require(guard.adopted is None and guard.evidence is None)
        counts["unchanged"] += 1
    else:
        _require(
            guard.adopted
            == {
                "turn": 2,
                "issued": 2,
                "position": 1,
                "kind": "address_field",
                "receipt": "diagnostic" if mode == "timeout" else "nonempty",
            }
        )
        counts["adopted"] += 1
        if mode == "timeout":
            _require(guard.evidence is None)
        elif guard.evidence == {"state": "unverified"}:
            counts["unverified"] += 1
        else:
            _require(
                guard.evidence
                == {"scope": "slices", "state": "complete", "rows": len(pages), "populated": len(pages)}
            )
            counts["complete"] += 1
            counts["slices"] += len(pages)
    return counts


def reproduce(source, jq, cache_source):
    _require(all(version(k) == v for k, v in stream.loop._VERSIONS.items()))
    _require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    ctx = Box(
        template=backend.queries._templates(source)["jq"],
        api=backend.coach_dispatch._dispatcher(source),
        count=stream.cache.load(cache_source),
        program=stream.loop._compile(source, True, shadow=True),
    )
    totals = Counter()
    groups = {}
    with backend.table._sandbox(jq, query_tools=True) as ctx.folder:
        for spec in product(_SERVICES, _MODES, _KINDS, (False, True)):
            stats = _run(ctx, spec)
            groups.setdefault(spec[1] + ("_arrays" if spec[-1] else "_rows"), Counter()).update(stats)
            totals.update(stats)
    return {
        "version": 1,
        "synthetic": True,
        "model_calls": 0,
        "holmes_commit": backend.upstream.SHA,
        "counter_source": stream.cache.SHA,
        "dependencies": stream.loop._VERSIONS,
        "jq_version": backend.endpoint_controls._VERSION,
        "per_schedule": totals,
        "groups": groups,
    }


def main(argv=None):
    lab._main(argv, reproduce, __doc__)


if __name__ == "__main__":
    main()
