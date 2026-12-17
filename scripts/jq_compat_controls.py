"""Check object-field fallback syntax on three pinned jq builds using fixed synthetic data only."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import endpoint_controls
from triage import holmes_io

# No expression, value or filter comes from a recorded tool call or an external file.
_PATH = '.metadata.labels["sample.test/owner-id"]'
_HEAD = "[.items[] | select(.keep) | "
_OBJECT = "{id: .id, owner: VALUE, images: [.spec.containers[] | {name, image: .image}]}"
_CASES = {
    "direct": ("{owner: VALUE}", ".value"),
    "quoted_key": ('{"owner": VALUE, id: .id}', _PATH),
    "nested": (_OBJECT, _PATH),
    "inner_object": ("{metadata: {owner: VALUE}, id: .id}", ".metadata.value"),
}
_MISSING = object()
_VALUES = (_MISSING, None, False, True, 0, "", [], {}, "north")
_VERSIONS = ("jq-1.6", "jq-1.7.1", "jq-1.8.1")


def _require(ok):
    if not ok:
        raise ValueError("unexpected fallback control")


def _expressions(case):
    obj, path = _CASES[case]
    rhs = path + ' // "unset"'
    return {
        arm: _HEAD + obj.replace("VALUE", expression) + "]"
        for arm, expression in (("plain", rhs), ("grouped", "(" + rhs + ")"))
    }


def _sample(case, order):
    _require(case in _CASES and order in ("forward", "reverse", "no_matches"))
    rows, expected = [], []
    for i, value in enumerate(_VALUES):
        metadata = {"labels": {}}
        images = [{"name": f"part-{j}", "image": f"v{i}-{j}"} for j in range(i % 3)]
        record = {"keep": order != "no_matches", "id": i, "metadata": metadata, "spec": {"containers": images}}
        if value is not _MISSING:
            record["value"] = metadata["value"] = metadata["labels"]["sample.test/owner-id"] = value
        rows.append(record)
        if not record["keep"]:
            continue
        # Identity matters. Python equality would incorrectly treat zero like false.
        out = {"owner": "unset" if value is _MISSING or value is None or value is False else value}
        if case == "inner_object":
            out = {"metadata": out}
        if case != "direct":
            out["id"] = i
        if case == "nested":
            out["images"] = images
        expected.append(out)
    rows.insert(2, {"id": 900, "keep": False, "value": "must not pass"})
    if order == "reverse":
        rows.reverse()
        expected.reverse()
    return json.dumps({"items": rows}, allow_nan=False).encode() + b"\n", expected


def _outcome(process, expected):
    if process.returncode == 3:
        error = process.stderr.decode("utf8").strip()
        _require(
            not process.stdout
            and error.startswith("jq: error: syntax error, unexpected //, expecting '}'")
            and error.endswith("jq: 1 compile error")
        )
        return "compile_error"
    _require(process.returncode == 0 and not process.stderr)
    _require(holmes_io._same_json(json.loads(process.stdout), expected))
    return "matched"


def experiment(version, run):
    _require(version in _VERSIONS)
    counts = Counter()
    cases = {}
    for case in _CASES:
        results = {}
        for order in ("forward", "reverse", "no_matches"):
            payload, expected = _sample(case, order)
            arms = {}
            for arm, expression in _expressions(case).items():
                result = _outcome(run(expression, payload), expected)
                fails = version in ("jq-1.6", "jq-1.7.1") and arm == "plain"
                _require(result == ("compile_error" if fails else "matched"))
                arms[arm] = result
                counts[arm + "_" + result] += 1
                if result == "matched":
                    counts[arm + "_rows"] += len(expected)
            results[order] = arms
        cases[case] = results
    return {"counts": dict(counts), "cases": cases}


def reproduce(paths):
    _require(sys.platform == "linux" and set(paths) == set(_VERSIONS))
    versions = {}
    for version in _VERSIONS:
        with endpoint_controls._verified_jq(paths[version], expected=version) as run:
            versions[version] = experiment(version, run)
    return {"version": 1, "synthetic": True, "builds": versions}


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--jq16", type=Path, required=True)
    cli.add_argument("--jq171", type=Path, required=True)
    cli.add_argument("--jq181", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args(argv)
    try:
        _require(not args.out.exists() and not args.out.is_symlink())
        paths = dict(zip(_VERSIONS, (args.jq16, args.jq171, args.jq181), strict=True))
        report = reproduce(paths)
        text = json.dumps(report, indent=2, allow_nan=False) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as out:
            out.write(text)
    except Exception:  # noqa: BLE001 - hide local paths, command output and fixture details
        cli.exit(2, "Cannot verify pinned jq controls or write the report.\n")
    print(json.dumps({k: v["counts"] for k, v in report["builds"].items()}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
