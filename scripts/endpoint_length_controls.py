"""Compare EndpointSlice array counts to jq string lengths on fixed synthetic inputs only."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import endpoint_controls as controls

# Read the actual port numbers from the enclosing slice for local verification only.
_QUERY = """
[.items[] | {
    present: has("endpoints"),
    tostring_chars: (.endpoints | tostring | length),
    tostring_utf8_bytes: (.endpoints | tostring | utf8bytelength),
    endpoint_count: (if (.endpoints | type) == "array" then (.endpoints | length) else null end),
    ports: [.ports[] | .port]
}]
"""


def _fixtures():
    def member(name, index=1):
        return {"addresses": [f"192.0.2.{index}"], "targetRef": {"name": name}}

    # The Unicode and malformed cases probe JSON behavior, not Kubernetes admission.
    # Adding 53 ASCII characters costs exactly as much as a comma and a second short member.
    cases = {
        "one_short": [member("a")],
        "one_long": [member("a" * 54)],
        "two_short": [member("a"), member("b", 2)],
        "one_unicode": [member("车")],
        "one_extra_port": [member("a")],
        "empty": [],
        "missing": None,
        "null": None,
        "object": {},
        "string": "[]",
        "number": 2,
        "boolean": False,
    }
    items = {}
    for case, value in cases.items():
        item = {
            "apiVersion": "discovery.k8s.io/v1",
            "kind": "EndpointSlice",
            "addressType": "IPv4",
            "ports": [{"name": "http", "port": 8080}],
        }
        if case == "one_extra_port":
            item["ports"].append({"name": "metrics", "port": 9090})
        if case != "missing":
            item["endpoints"] = value
        items[case] = item
    return items


def _expected(item):
    """Independent counts for these fixtures. jq tostring leaves strings unquoted."""
    value = item.get("endpoints")
    text = (
        value
        if isinstance(value, str)
        else json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    )
    return {
        "present": "endpoints" in item,
        "tostring_chars": len(text),
        "tostring_utf8_bytes": len(text.encode("utf8")),
        "endpoint_count": len(value) if isinstance(value, list) else None,
        "ports": [p["port"] for p in item["ports"]],
    }


def reproduce(path):
    fixtures = _fixtures()
    data = {
        "apiVersion": "discovery.k8s.io/v1",
        "kind": "EndpointSliceList",
        "items": list(fixtures.values()),
    }
    with controls._verified_jq(path) as run:
        process = run(_QUERY, json.dumps(data).encode("ascii") + b"\n")
    if process.returncode or process.stderr:
        raise ValueError("unexpected jq failure")
    rows = json.loads(process.stdout)
    expected = [_expected(item) for item in fixtures.values()]
    # Require exact JSON types, including numeric zero vs false and one vs true.
    if json.dumps(rows, sort_keys=True, allow_nan=False) != json.dumps(
        expected, sort_keys=True
    ):
        raise ValueError("unexpected synthetic projection")
    counts = {}
    for case, row in zip(fixtures, rows, strict=True):
        counts[case] = {
            "endpoint_count": row["endpoint_count"],
            "tostring_chars": row["tostring_chars"],
            "tostring_utf8_bytes": row["tostring_utf8_bytes"],
            "slice_port_count": len(row["ports"]),
        }
    known = [r for r in rows if r["endpoint_count"] is not None]
    return {
        "version": 1,
        "jq_version": controls._VERSION,
        "summary": {
            "synthetic_slices": len(rows),
            "arrays": len(known),
            "unknown_counts": len(rows) - len(known),
            "array_length_mismatches": sum(
                r["tostring_chars"] != r["endpoint_count"] for r in known
            ),
        },
        "counts": counts,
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
            dest.write(json.dumps(result, indent=2, allow_nan=False) + "\n")
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        cli.exit(2, "Cannot verify jq, synthetic counts or output file.\n")
    print(json.dumps(result["summary"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
