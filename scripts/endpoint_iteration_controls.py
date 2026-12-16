"""Isolate identical jq null-iteration errors on fixed synthetic JSON, not API validation."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import endpoint_controls as controls

# Built-in literals only. The middle arm changes port scope without adding a null check.
_QUERIES = {
    "required": {
        "nested": ".items[] | {e:[.endpoints[] | {a:[.addresses[]],p:[.ports[] | .port]}]}",
        "slice_only": ".items[] | . as $slice | {e:[.endpoints[] | {a:[.addresses[]],p:[$slice.ports[] | .port]}]}",
        "slice_guarded": (
            ".items[] | . as $slice | {e:[.endpoints[] | {a:[.addresses[]],"
            "p:(if $slice.ports == null then null else [$slice.ports[] | .port] end)}]}"
        ),
    },
    "default_endpoints": {
        "nested": ".items[] | {e:[(.endpoints // [])[] | {a:.addresses,p:[.ports[] | .port]}]}",
        "slice_only": (
            ".items[] | . as $slice | {e:[(.endpoints // [])[] | {a:.addresses,p:[$slice.ports[] | .port]}]}"
        ),
        "slice_guarded": (
            ".items[] | . as $slice | {e:[(.endpoints // [])[] | {a:.addresses,"
            "p:(if $slice.ports == null then null else [$slice.ports[] | .port] end)}]}"
        ),
    },
}


def _fixtures():
    data, _, _ = controls._fixtures()
    source = data["items"][0]
    member = source["endpoints"][0]
    item = {**source, "endpoints": [member]}
    # Defensive JSON controls only. Supply even the nonstandard member ports to
    # make addresses the sole missing iterator. No Kubernetes admission assumed.
    extra = {"ports": item["ports"]}
    return {
        "items_empty": [],
        "endpoints_empty": [{**item, "endpoints": []}],
        "endpoints_missing": [{k: v for k, v in item.items() if k != "endpoints"}],
        "endpoints_null": [{**item, "endpoints": None}],
        "addresses_missing": [{**item, "endpoints": [extra]}],
        "addresses_null": [{**item, "endpoints": [{**extra, "addresses": None}]}],
        "all_paths_present": [{**item, "endpoints": [{**member, **extra}]}],
        "ports_at_slice": [item],
        "ports_missing": [{k: v for k, v in item.items() if k != "ports"}],
        "ports_null": [{**item, "ports": None}],
        "ports_empty": [{**item, "ports": []}],
        "distinct_slices": data["items"],
    }


def _expected(items, template, arm):
    """Construct the complete expected output stream without invoking jq."""
    rows = []
    outcome = "no_endpoints" if items else "no_slices"
    for item in items:
        members = item.get("endpoints")
        if members is None and template == "required":
            return "jq_iterate", None
        projected = []
        for member in members or []:
            addresses = member.get("addresses")
            if addresses is None and template == "required":
                return "jq_iterate", None
            ports = (member if arm == "nested" else item).get("ports")
            if ports is None and arm != "slice_guarded":
                return "jq_iterate", None
            if addresses is None:
                outcome = "null_addresses"
            elif ports is None:
                outcome = "null_ports"
            else:
                outcome = "values" if ports else "empty_ports"
            projected.append(
                {
                    "a": addresses,
                    "p": None if ports is None else [p["port"] for p in ports],
                }
            )
        rows.append({"e": projected})
    return outcome, rows


def _verify(process, expected):
    if expected is None:
        if controls._diagnostic(process) != "jq_iterate":
            raise ValueError("missing synthetic null iteration")
        return process.stderr.decode("utf8").strip()
    if process.returncode or process.stderr:
        raise ValueError("unexpected jq failure")
    actual = [json.loads(line) for line in process.stdout.splitlines()]
    if json.dumps(actual, sort_keys=True, allow_nan=False) != json.dumps(
        expected, sort_keys=True
    ):
        raise ValueError("unexpected synthetic projection")
    return None


def reproduce(path):
    cases = _fixtures()
    diagnostics = set()
    counts = {}
    results = {}
    with controls._verified_jq(path) as run:
        for template, arms in _QUERIES.items():
            counts[template] = dict.fromkeys(arms, 0)
            results[template] = {}
            for name, items in cases.items():
                data = {
                    "apiVersion": "discovery.k8s.io/v1",
                    "kind": "EndpointSliceList",
                    "items": items,
                }
                payload = json.dumps(data).encode("ascii") + b"\n"
                results[template][name] = {}
                for arm, expression in arms.items():
                    outcome, expected = _expected(items, template, arm)
                    diagnostic = _verify(run(expression, payload), expected)
                    if diagnostic:
                        diagnostics.add(diagnostic)
                        counts[template][arm] += 1
                    results[template][name][arm] = outcome
    if len(diagnostics) != 1:
        raise ValueError("different synthetic null diagnostics")
    return {
        "version": 1,
        "jq_version": controls._VERSION,
        "scope": "synthetic_json_only_no_api_validation",
        "summary": {
            "cases": len(cases),
            "queries": len(cases) * sum(map(len, _QUERIES.values())),
            "distinct_null_diagnostics": len(diagnostics),
            "null_iterations": counts,
        },
        "outcomes": results,
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument(
        "--jq",
        type=Path,
        required=True,
        help="local jq 1.8.1 Windows or Linux AMD64 executable",
    )
    cli.add_argument("--out", type=Path, required=True, help="new JSON file")
    args = cli.parse_args(argv)
    try:
        if args.out.exists() or args.out.is_symlink():
            cli.error("use a new filename")
        result = reproduce(args.jq)
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(
                json.dumps(result, indent=2, allow_nan=False, sort_keys=True) + "\n"
            )
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        cli.exit(2, "Cannot verify jq, synthetic iteration controls or output file.\n")
    print(json.dumps(result["summary"], sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
