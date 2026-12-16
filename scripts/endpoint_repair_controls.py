"""Verify the EndpointSlice rewriter using only built-in synthetic inputs and jq expressions."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import endpoint_controls as controls
from triage import endpoint_repair, holmes_io


def _fixture(reverse):
    data, _, _ = controls._fixtures()
    items = data["items"]
    for i, label in enumerate(("excluded", "absent", "null", "empty"), 1):
        item = {
            "apiVersion": "discovery.k8s.io/v1",
            "kind": "EndpointSlice",
            "addressType": "IPv4",
            "endpoints": [
                {
                    "targetRef": {"name": label},
                    "addresses": [f"192.0.2.{i + 10}"],
                    "conditions": {"ready": i % 2 == 0},
                }
            ],
        }
        if label != "absent":
            item["ports"] = {"excluded": [{"port": 443, "name": "tls"}], "null": None, "empty": []}[label]
        if label == "excluded":
            items.insert(1, item)
        else:
            items.append(item)
    for item, name in zip(items, ("first", "excluded", "second", "absent", "null", "empty"), strict=True):
        labels = {"suite.ip": "skip" if name == "excluded" else "chosen.ports"}
        item["metadata"] = {"name": name, "labels": labels}
        if reverse:
            item["endpoints"].reverse()
            if item.get("ports"):
                item["ports"].reverse()
    if reverse:
        items.reverse()
    return data


@dataclass(frozen=True)
class _Template:
    text: str
    wrapped: bool
    direct: bool
    bad_address: bool
    ports: str


def _templates():
    # Dotted label strings are literals. They must survive both types of edit.
    for wrapped, prefix in (
        (False, '.items[] | select(.metadata.labels["suite.ip"] == "chosen.ports") | '),
        (True, '[.items | .[] | select(.metadata.labels["suite.ip"] | test("^chosen[.]ports$")) | '),
    ):
        start = prefix + "{owner:.metadata.name, listed:.ports, "
        end = "}]" if wrapped else "}"
        for path in (".endpoints[].addresses[].ip", ".endpoints[]?.addresses[]?.ip"):
            fields = "hosts:[" + path + "], states:[.endpoints[].conditions.ready]"
            yield _Template(start + fields + end, wrapped, True, True, "parent")
        for address in (".addresses", "[.addresses[].ip]", "[.addresses[]?.ip]"):
            for mode, extra in (
                ("parent", ""),
                ("plain", ", listener:.ports"),
                ("numbers", ", listener:[.ports[]?|.port]"),
                ("fields", ", listener:[.ports[]|{port,name}]"),
            ):
                fields = "members:[.endpoints[]? | {host:.targetRef.name, ips:" + address
                text = start + fields + ", active:.conditions.ready" + extra + "}]" + end
                yield _Template(text, wrapped, False, address != ".addresses", mode)


def _listeners(ports, projection, before):
    if before:
        # Plain missing fields produce null. The optional iterator produces no elements.
        return [] if projection == "numbers" else None
    if ports is None or projection == "plain":
        return ports
    if projection == "numbers":
        return [p["port"] for p in ports]
    return [{"port": p["port"], "name": p["name"]} for p in ports]


def _expected(data, case, *, before=False):
    """Python oracle from the fixture, independent of the jq parser and generated edits."""
    rows = []
    for item in data["items"]:
        name = item["metadata"]["name"]
        if name == "excluded":
            continue
        ports = item.get("ports")
        row = {"owner": name, "listed": ports}
        endpoints = item["endpoints"]
        if case.direct:
            row["hosts"] = [ip for member in endpoints for ip in member["addresses"]]
            row["states"] = [member["conditions"]["ready"] for member in endpoints]
        else:
            row["members"] = []
            for member in endpoints:
                entry = {
                    "host": member["targetRef"]["name"],
                    "ips": member["addresses"],
                    "active": member["conditions"]["ready"],
                }
                if case.ports != "parent":
                    entry["listener"] = _listeners(ports, case.ports, before)
                row["members"].append(entry)
        rows.append(row)
    return [rows] if case.wrapped else rows


def _verify(actual, expected):
    """Preserve JSON types, stream boundaries, aliases, key order and every array position."""
    if type(actual) is not type(expected):
        raise ValueError("synthetic type mismatch")
    if isinstance(expected, dict):
        if list(actual) != list(expected):
            raise ValueError("synthetic field mismatch")
        for key in expected:
            _verify(actual[key], expected[key])
    elif isinstance(expected, list):
        for left, right in zip(actual, expected, strict=True):
            _verify(left, right)
    elif actual != expected:
        raise ValueError("synthetic value mismatch")


def _read(process):
    if process.returncode or process.stderr:
        raise ValueError("unexpected jq failure")
    return [holmes_io.parse_json(line) for line in process.stdout.splitlines()]


def reproduce(path):
    templates = list(_templates())
    counts = Counter(templates=len(templates))
    with controls._verified_jq(path) as run:
        for reverse in (False, True):
            data = _fixture(reverse)
            payload = json.dumps(data).encode("ascii") + b"\n"
            counts["input_orders"] += 1
            for case in templates:
                original = run(case.text, payload)
                candidate = endpoint_repair._rewrite(case.text)
                expected = _expected(data, case)
                counts["original_queries"] += 1
                if not case.bad_address and case.ports == "parent":
                    if candidate is not None:
                        raise ValueError("changed a correct query")
                    _verify(_read(original), expected)
                    counts["unchanged_controls"] += 1
                    continue
                if not candidate or candidate == case.text:
                    raise ValueError("missing synthetic edit")
                if case.bad_address or case.ports == "fields":
                    issue = "jq_index" if case.bad_address else "jq_iterate"
                    if controls._diagnostic(original) != issue:
                        raise ValueError("unexpected original diagnostic")
                    counts[issue] += 1
                else:
                    _verify(_read(original), _expected(data, case, before=True))
                    counts["silent_port_loss"] += 1
                _verify(_read(run(candidate, payload)), expected)
                counts["verified_edits"] += 1
                rows = expected[0] if case.wrapped else expected
                counts["verified_slice_rows"] += len(rows)
                counts["verified_member_rows"] += sum(len(row.get("members", [])) for row in rows)
    return dict(counts)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--jq", type=Path, required=True, help="local jq 1.8.1 Windows or Linux AMD64 executable")
    cli.add_argument("--out", type=Path, required=True, help="new JSON file")
    args = cli.parse_args(argv)
    try:
        if args.out.exists() or args.out.is_symlink():
            cli.error("use a new filename")
        counts = reproduce(args.jq)
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(json.dumps(counts, indent=2) + "\n")
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        cli.exit(2, "Cannot verify jq, synthetic query controls or output file.\n")
    print(json.dumps(counts))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
