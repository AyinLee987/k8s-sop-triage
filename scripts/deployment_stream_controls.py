"""Exercise version gating on fixed Deployment projections in the pinned, offline Holmes loop.

Only locally specified probes and mock resource pages. The SDK response never
selects the executable, the simulated backend program or the host version.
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

from scripts import cart_stream_cache as cache
from scripts import cart_stream_dispatch as loop
from scripts import deployment_fallback_controls as lab
from scripts import dispatch_draft_controls as mixed
from scripts import dispatch_stream_case as case
from triage import deployment_stream, holmes_io, query_outcome, query_review

_require = loop._require
_ARMS = ("original", "unknown", "verified")


def _fixed(grouped, reverse):
    params = lab._fixed(grouped)
    if reverse:
        params["jq_expr"] = params["jq_expr"].replace(
            "l: .livenessProbe, r: .readinessProbe", "r: .readinessProbe, l: .livenessProbe"
        )
    return params


def _batch(params):
    return [mixed.addresses._assistant(mixed._call("probes", mixed._JQ, params))]


def _read(ctx, label, given, expected, pages):
    _require(label == "probes" and holmes_io._same_json(given, expected))
    return lab.deployments.paged._capture(ctx.folder, ctx.template, expected, lab.deployments._URL, pages)


def _arm(ctx, pages, reverse, arm):
    known = arm == "verified"
    older = ctx.version in ("jq-1.6", "jq-1.7.1")
    adopted = known and older
    failed = older and not adopted
    original = _fixed(False, reverse)
    expected = _fixed(adopted, reverse)
    counts = []

    def backend(label, given):
        value, reads = _read(ctx, label, given, expected, pages)
        counts.append(reads)
        return value

    selector = partial(deployment_stream.DeploymentStream, jq_version=ctx.version if known else None)
    api = mixed.coach_dispatch._dispatcher(ctx.source)
    env, records = case.run(
        ctx.programs[arm != "original"],
        ctx.count,
        arm,
        api,
        backend,
        _batch(original),
        _batch(expected),
        reverse=False,
        selector=selector,
    )
    if arm == "original":
        _require(env.guard is None)
    else:
        _require(env.guard is not None and env.guard.position == (1 if adopted else None))
    (reads,) = counts
    (triplet,) = records.values()
    result = triplet[2]["result"]
    _require(result["status"] == "success" and not api.counts.errors)
    data = holmes_io.parse_object(result["data"])
    lab._check(data, pages, reads, failed, expression=original["jq_expr"])
    if failed:
        _require(query_outcome.assess(*triplet, issued=1, turn=1, reason="jq_fallback") == "exact")
    else:
        state = "nonempty" if data["results"] else "empty"
        _require(query_review._classify("jq", expected, data) == state)
    return Counter(
        streams=1,
        edits=int(adopted),
        compile_errors=int(failed),
        pages=reads,
        selected=len(data["results"]),
        empty=int(not failed and not data["results"]),
    ), (records, env.history)


def reproduce(source, paths, cache_source):
    _require(set(paths) == set(lab._VERSIONS))
    _require(all(version(k) == v for k, v in loop._VERSIONS.items()))
    _require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    ctx = Box(
        source=source,
        count=cache.load(cache_source),
        template=lab.deployments.queries._templates(source)["jq"],
        programs={b: loop._compile(source, b, shadow=b) for b in (False, True)},
    )
    results = {}
    for build in lab._VERSIONS:
        ctx.version = build
        totals = {arm: Counter() for arm in _ARMS}
        with lab.deployments.table._sandbox(paths[build], query_tools=True, expected=build) as ctx.folder:
            for pages in lab._layouts():
                by_order = []
                for reverse in (False, True):
                    outcomes = {}
                    stats = {}
                    for arm in _ARMS:
                        stats[arm], outcomes[arm] = _arm(ctx, pages, reverse, arm)
                        totals[arm].update(stats[arm])
                    mixed._identical(outcomes["original"], outcomes["unknown"])
                    if build == "jq-1.8.1":
                        mixed._identical(outcomes["original"], outcomes["verified"])
                    by_order.append(stats)
                _require(by_order[0] == by_order[1])
        results[build] = totals
    return {
        "holmes_ref": lab.deployments.upstream.SHA,
        "dependencies": loop._VERSIONS,
        "counter_source": cache.SHA,
        "synthetic": True,
        "model_calls": 0,
        "builds": results,
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for field in ("source", "jq16", "jq171", "jq181", "cache-source", "out"):
        cli.add_argument("--" + field, type=Path, required=True)
    args = cli.parse_args(argv)
    try:
        _require(not args.out.exists() and not args.out.is_symlink())
        paths = dict(zip(lab._VERSIONS, (args.jq16, args.jq171, args.jq181), strict=True))
        report = reproduce(args.source, paths, args.cache_source)
        with args.out.open("x", encoding="utf8", newline="\n") as out:
            out.write(json.dumps(report, allow_nan=False, sort_keys=True, indent=2) + "\n")
    except Exception:  # noqa: BLE001 - never expose intermediate outputs
        cli.exit(2, "Cannot verify versioned Deployment streams.\n")
    print(json.dumps(report["builds"]))


if __name__ == "__main__":
    main()
