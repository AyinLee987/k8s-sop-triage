"""Paged, digest-pinned Holmes controls for a fallback inside a Deployment projection.

Only the two literal expressions and local fixtures below enter the sandbox.
There are no archived expressions, kubectl client, model or cluster requests.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import container_projection_controls as deployments
from triage import holmes_io, jq_fallback, query_outcome, query_review

_require = deployments._require
_VERSIONS = deployments.jq_compat_controls._VERSIONS
_KEY = "test.invalid/slot"
_VALUE = '.metadata.annotations["test.invalid/slot"] // "missing tag"'
_BEGIN = (
    '.items[] | select(.metadata.name == "a" or .metadata.name == "b" or .metadata.name == "c")'
    " | {key: .metadata.name, tag: "
)
_END = ", parts: [.spec.template.spec.containers[] | {name, l: .livenessProbe, r: .readinessProbe}]}"
_PLAIN = _BEGIN + _VALUE + _END
_GROUPED = _BEGIN + "(" + _VALUE + ")" + _END
_MISSING = object()
_VALUES = ((_MISSING, None, False), (True, 0, ""), ([], {}, "canary"))
_NAMES = ("a", "b", "c")


def _fixed(grouped):
    return {
        "namespace": "boutique",
        "kind": "deployments",
        "label_selector": "",
        "field_selector": "",
        "jq_expr": _GROUPED if grouped else _PLAIN,
    }


def _object(name, value):
    metadata = {"name": name, "namespace": "boutique"}
    if value is not _MISSING:
        metadata["annotations"] = {_KEY: value}
    probes = [
        {"name": "web", "livenessProbe": {"initialDelaySeconds": 2}},
        {"name": "worker", "readinessProbe": {"periodSeconds": 4}},
    ]
    return {"metadata": metadata, "spec": {"template": {"spec": {"containers": probes}}}}


def _fixture(layout, values):
    selected = [_object(n, v) for n, v in zip(_NAMES, values, strict=True)]
    other = _object("not-selected", "outside")
    if layout == "single":
        return [[*selected, other]]
    if layout == "split":
        return [[other], selected]
    if layout == "reverse_split":
        return [[selected[2], other], selected[1::-1]]
    if layout == "no_matches":
        return [[other]]
    _require(layout == "empty")
    return [[]]


def _expected(pages):
    out = []
    for page in pages:
        for obj in page:
            meta = obj["metadata"]
            name = meta["name"]
            if name not in _NAMES:
                continue
            tag = meta.get("annotations", {}).get(_KEY)
            out.append(
                {
                    "key": name,
                    "tag": "missing tag" if tag is None or tag is False else tag,
                    "parts": [
                        {"name": "web", "l": {"initialDelaySeconds": 2}, "r": None},
                        {"name": "worker", "l": None, "r": {"periodSeconds": 4}},
                    ],
                }
            )
    return out


def _check(data, pages, reads, failed, *, expression=_PLAIN):
    _require(
        type(reads) is int and all(type(data[k]) is int for k in ("total_items_processed", "matches_found"))
    )
    _require(data["scope"] == {"resource": "deployments", "api_version": "apps/v1", **deployments._SCOPE})
    _require(data["notes"] == [])
    if failed:
        _require(reads == 1 and data["total_items_processed"] == data["matches_found"] == 0)
        _require(data["results"] == [] and jq_fallback.confirmed(expression, data["stderr"]))
        return
    rows = _expected(pages)
    _require(reads == len(pages) and data["total_items_processed"] == sum(map(len, pages)))
    _require(data["matches_found"] == len(rows) and data["stderr"] is None)
    _require(holmes_io._same_json(data["results"], rows))


def _run(api, folder, template, version, grouped, pages):
    params = _fixed(grouped)
    requests = []

    def backend(given):
        _require(holmes_io._same_json(given, params))
        out, reads = deployments.paged._capture(folder, template, params, deployments._URL, pages)
        requests.append(reads)
        return out

    triplet = deployments.paged.dispatch(api, params, backend)
    (reads,) = requests
    result = holmes_io.parse_object(triplet[2]["result"]["data"])
    failed = not grouped and version != "jq-1.8.1"
    _check(result, pages, reads, failed)
    if failed:
        _require(query_outcome.assess(*triplet, issued=1, turn=1, reason="jq_fallback") == "exact")
    else:
        state = "nonempty" if result["results"] else "empty"
        _require(query_review._classify("jq", params, result) == state)
    return result, Counter(
        requests=1,
        reads=reads,
        compile_errors=int(failed),
        processed=result["total_items_processed"],
        selected=len(result["results"]),
    )


def _layouts():
    for layout in ("single", "split", "reverse_split"):
        for values in _VALUES:
            yield _fixture(layout, values)
    for layout in ("empty", "no_matches"):
        yield _fixture(layout, _VALUES[0])


def reproduce(source, paths):
    _require(sys.platform == "linux" and set(paths) == set(_VERSIONS))
    _require(jq_fallback.grouped(_PLAIN) == _GROUPED and jq_fallback.grouped(_GROUPED) is None)
    template = deployments.queries._templates(source)["jq"]
    api = deployments.coach_dispatch._dispatcher(source)
    builds = {}
    reference = None
    for version in _VERSIONS:
        normal, grouped = Counter(), Counter()
        successful = []
        with deployments.table._sandbox(paths[version], query_tools=True, expected=version) as folder:
            for pages in _layouts():
                before, first = _run(api, folder, template, version, False, pages)
                after, second = _run(api, folder, template, version, True, pages)
                if version == "jq-1.8.1":
                    _require(holmes_io._same_json(before, after))
                normal.update(first)
                grouped.update(second)
                successful.append(after)
        if reference is None:
            reference = successful
        _require(holmes_io._same_json(reference, successful))
        builds[version] = {"original": dict(normal), "grouped": dict(grouped)}
    _require(not api.counts.errors)
    return {
        "version": 1,
        "synthetic": True,
        "model_calls": 0,
        "holmes_commit": deployments.upstream.SHA,
        "builds": builds,
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("source", "jq16", "jq171", "jq181", "out"):
        cli.add_argument("--" + name, required=True, type=Path)
    args = cli.parse_args(argv)
    try:
        _require(not args.out.exists() and not args.out.is_symlink())
        paths = dict(zip(_VERSIONS, (args.jq16, args.jq171, args.jq181), strict=True))
        report = reproduce(args.source, paths)
        with args.out.open("x", encoding="utf8", newline="\n") as out:
            out.write(json.dumps(report, allow_nan=False, sort_keys=True, indent=2) + "\n")
    except Exception:  # noqa: BLE001 - never expose shell output
        cli.exit(2, "Cannot verify Deployment fallback controls.\n")
    print(json.dumps(report["builds"]))


if __name__ == "__main__":
    main()
