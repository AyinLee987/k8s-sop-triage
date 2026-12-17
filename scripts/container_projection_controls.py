"""Compare three fixed Deployment projections on synthetic pages through pinned Holmes and jq."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import coach_dispatch, jq_compat_controls
from scripts import log_arguments_repro as upstream
from scripts import paged_query_controls as paged
from scripts import query_argument_controls as queries
from scripts import table_selector_controls as table
from triage import holmes_io, query_arguments, query_review

_URL = "/apis/apps/v1/namespaces/boutique/deployments?limit=500"
_SCOPE = {"namespace": "boutique", "field_selector": None, "label_selector": None}
_HEAD = (
    ".items[] | {deployment:.metadata.name,namespace:.metadata.namespace,"
    "uid:.metadata.uid,resourceVersion:.metadata.resourceVersion,"
)
_PATH = ".spec.template.spec.containers"
_EXPRESSIONS = {
    "images": _HEAD + "images:[" + _PATH + "[]?.image | select(. != null)]}",
    "second": _HEAD + "second:" + _PATH + "[1].image}",
    "ordered": _HEAD + "containers:(" + _PATH + ' | if type == "array" then map({name,image}) else null end)}',
}

# The sparse and absent cases model incomplete input. They need not be admissible manifests.
_APP = ("web", "store:v1")
_PROXY = ("proxy", "mesh:v2")
_GAP = ("aux", None)
_CASES = {
    "one": [_APP],
    "two": [_APP, _PROXY],
    "reversed": [_PROXY, _APP],
    "middle_gap": [_APP, _GAP, _PROXY],
    "final_gap": [_APP, _GAP],
    "first_gap": [_GAP, _APP, _PROXY],
    "same_image": [_APP, ("worker", _APP[1])],
    "absent": None,
}
_LAYOUTS = ("single", "split", "reverse_split", "empty")
_FIELDS = ("name", "namespace", "uid", "resourceVersion")


def _require(ok):
    if not ok:
        raise ValueError("unexpected deployment control")


def _fixed(arm):
    return {"kind": "deployments", **_SCOPE, "jq_expr": _EXPRESSIONS[arm]}


def _fixture(case):
    # An unrelated init container must never shift ordinary container positions.
    meta = {
        "namespace": "boutique",
        "name": case.replace("_", "-"),
        "uid": f"fixture-{case}",
        "resourceVersion": f"r-{case}",
    }
    spec = {"initContainers": [{"name": "setup", "image": "init:v1"}]}
    values = _CASES[case]
    if values is not None:
        spec["containers"] = [
            {"name": name, "command": ["private-fixture"], **({"image": image} if image else {})}
            for name, image in values
        ]
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": meta,
        "spec": {"template": {"spec": spec}},
    }


def _pages(layout):
    _require(layout in _LAYOUTS)
    if layout == "empty":
        return [[]]
    keys = list(_CASES)
    if layout == "reverse_split":
        keys.reverse()
    rows = [_fixture(key) for key in keys]
    return [rows] if layout == "single" else [rows[:3], rows[3:]]


def _expect(obj, arm):
    meta = obj["metadata"]
    identity = {("deployment" if f == "name" else f): meta[f] for f in _FIELDS}
    values = obj["spec"]["template"]["spec"].get("containers")
    if arm == "ordered":
        fields = None if values is None else [{"name": v["name"], "image": v.get("image")} for v in values]
        return {**identity, "containers": fields}
    if arm == "second":
        return {**identity, "second": values[1].get("image") if values and len(values) > 1 else None}
    _require(arm == "images")
    return {**identity, "images": [v["image"] for v in values or () if v.get("image") is not None]}


def _reply(folder, template, arm, pages, params):
    fixed = _fixed(arm)
    _require(holmes_io._same_json(queries._compact(fixed), params))
    return paged.reply(folder, template, fixed, _URL, pages)


def _dispatch(api, folder, template, arm, pages):
    parts = paged.dispatch(api, _fixed(arm), lambda p: _reply(folder, template, arm, pages, p))
    request, reply, client = parts
    _require(query_arguments.receipt_consistent(client, request, reply))
    return holmes_io.parse_object(client["result"]["data"])


def _results(data, pages, arm):
    expected = [_expect(obj, arm) for page in pages for obj in page]
    _require(query_review._classify("jq", _fixed(arm), data) == ("nonempty" if expected else "empty"))
    _require(
        holmes_io._same_json(
            data,
            {
                "scope": {"resource": "deployments", "api_version": "apps/v1", **_SCOPE},
                "matches_found": len(expected),
                "total_items_processed": len(expected),
                "notes": [],
                "stderr": None,
                "results": expected,
            },
        )
    )
    return data["results"]


def _compare(arms):
    # Positional comparisons only after verifying complete, identical object order for each arm.
    totals = Counter()
    for images, second, ordered in zip(arms["images"], arms["second"], arms["ordered"], strict=True):
        values = ordered["containers"]
        if values is None:
            state = "unknown_array"
        elif len(values) < 2:
            state = "no_second"
        elif values[1]["image"] is None:
            state = "second_missing_image"
        else:
            state = "second_visible"
        totals[state] += 1
        visible = images["images"]
        if len(visible) > 1:
            totals["two_visible_images"] += 1
            if visible[1] != second["second"]:
                totals["wrong_second_from_visible_images"] += 1
        if second["second"] is None:
            totals["null_second"] += 1
    return dict(sorted(totals.items()))


def _experiment(api, folder, template):
    stats = Counter()
    layouts = {}
    for layout in _LAYOUTS:
        pages = _pages(layout)
        arms = {}
        for arm in _EXPRESSIONS:
            data = _dispatch(api, folder, template, arm, pages)
            arms[arm] = _results(data, pages, arm)
            stats["requests"] += 1
            stats["page_reads"] += len(pages)
            stats["rows_checked"] += len(arms[arm])
        layouts[layout] = _compare(arms)
    _require(layouts["single"] == layouts["split"] == layouts["reverse_split"] and not layouts["empty"])
    return {"counts": dict(stats), "layouts": layouts}


def reproduce(source, paths):
    versions = jq_compat_controls._VERSIONS
    _require(sys.platform == "linux" and set(paths) == set(versions))
    template = queries._templates(source)["jq"]
    api = coach_dispatch._dispatcher(source)
    builds = {}
    for version in versions:
        with table._sandbox(paths[version], query_tools=True, expected=version) as folder:
            proc = subprocess.run(
                [str(folder / "jq"), "--version"],
                env={"HOME": str(folder)},
                cwd=folder,
                capture_output=True,
                check=True,
                timeout=5,
            )
            _require(not proc.stderr and proc.stdout.decode("ascii").strip() == version)
            builds[version] = _experiment(api, folder, template)
    _require(not api.counts.errors and all(builds[k] == builds[versions[0]] for k in versions))
    return {"version": 1, "synthetic": True, "model_calls": 0, "holmes_commit": upstream.SHA, "builds": builds}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("source", "jq16", "jq171", "jq181", "out"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        _require(not args.out.exists() and not args.out.is_symlink())
        paths = dict(zip(jq_compat_controls._VERSIONS, (args.jq16, args.jq171, args.jq181), strict=True))
        report = reproduce(args.source, paths)
        data = json.dumps(report, allow_nan=False, indent=2) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as out:
            out.write(data)
    except Exception:  # noqa: BLE001 - do not echo command lines or local paths
        parser.exit(2, "Cannot verify fixed Deployment controls.\n")
    print(json.dumps({k: v["counts"] for k, v in report["builds"].items()}))


if __name__ == "__main__":
    main()
