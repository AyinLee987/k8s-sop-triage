"""Compare fixed jq expressions on synthetic EndpointSlices and a core v1 Endpoints control only."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

# https://github.com/jqlang/jq/releases/download/jq-1.8.1/sha256sum.txt
_ASSETS = {
    "win32": (
        "jq-windows-amd64.exe",
        1_026_560,
        "23cb60a1354eed6bcc8d9b9735e8c7b388cd1fdcb75726b93bc299ef22dd9334",
    ),
    "linux": (
        "jq-linux-amd64",
        2_255_816,
        "020468de7539ce70ef1bceaf7cde2e8c4f2ca6c3afb84642aabc5c97d9fc2a0d",
    ),
}
_VERSION = "jq-1.8.1"
# Linux AMD64, used only by explicit compatibility controls.
# https://raw.githubusercontent.com/jqlang/jq/master/sig/v1.6/sha256sum.txt
# https://github.com/jqlang/jq/releases/download/jq-1.7.1/sha256sum.txt
_COMPAT = {
    "jq-1.6": ("jq-linux64", 3_953_824, "af986793a515d500ab2d35f8d2aecd656e764504b789b66d7e1a0b727a124c44"),
    "jq-1.7.1": (
        "jq-linux-amd64",
        2_319_424,
        "5942c9b0934e510ee61eb3e30273f1b3fe2590df93933a93d7c58b81d19c8ff5",
    ),
}

# Each slice has its own ports. Readiness alone cannot identify a slice or an endpoint.
_SLICES = (
    ("IPv4", (8080, 9090), (("a", "192.0.2.1", True), ("b", "192.0.2.2", False))),
    ("IPv6", (8443,), (("c", "2001:db8::1", False), ("d", "2001:db8::2", True))),
)


def _fixtures():
    items = []
    expected = {}
    for family, ports, members in _SLICES:
        endpoints = []
        for key, address, ready in members:
            endpoints.append(
                {"targetRef": {"name": key}, "addresses": [address], "conditions": {"ready": ready}}
            )
            expected[key] = {"a": [address], "p": list(ports), "r": ready}
        items.append(
            {
                "apiVersion": "discovery.k8s.io/v1",
                "kind": "EndpointSlice",
                "addressType": family,
                "ports": [{"name": f"tcp-{port}", "port": port} for port in ports],
                "endpoints": endpoints,
            }
        )
    slices = {"apiVersion": "discovery.k8s.io/v1", "kind": "EndpointSliceList", "items": items}
    core = {"apiVersion": "v1", "kind": "Endpoints", "subsets": [{"addresses": [{"ip": "192.0.2.3"}]}]}
    return slices, expected, core


# Only these literals form expressions. No recorded arguments or caller-provided jq text.
_LOCAL = ".items[] | .endpoints[]"
_BOUND = ".items[] as $slice | $slice.endpoints[]"
_OPTIONAL = "[.ports[]? | .port]"
_REQUIRED = "[.ports[] | .port]"
_BAD_ADDRESS = "[.addresses[].ip]"
_ADDRESS = "[.addresses[]]"


def _mapping(scope, address, ports):
    return f"[{scope} | {{k:.targetRef.name, a:{address}, p:{ports}, r:.conditions.ready}}]"


_QUERIES = {
    "address_stream": {
        "before": "[.items[] | .endpoints[]?.addresses[]?.ip]",
        "after": "[.items[] | .endpoints[]?.addresses[]?]",
    },
    "address_required": {
        "before": _mapping(_BOUND, _BAD_ADDRESS, "$slice.ports | map(.port)"),
        "after": _mapping(_BOUND, _ADDRESS, "$slice.ports | map(.port)"),
    },
    "address_optional": {
        "before": _mapping(_BOUND, "[.addresses[]?.ip]", "$slice.ports | map(.port)"),
        "after": _mapping(_BOUND, "[.addresses[]?]", "$slice.ports | map(.port)"),
    },
    "ports_plain": {
        "before": _mapping(_LOCAL, _ADDRESS, ".ports"),
        "after": _mapping(_BOUND, _ADDRESS, "$slice.ports"),
    },
    "ports_optional": {
        "before": _mapping(_LOCAL, _ADDRESS, _OPTIONAL),
        "after": _mapping(_BOUND, _ADDRESS, "[$slice.ports[]? | .port]"),
    },
    "ports_required": {
        "before": _mapping(_LOCAL, _ADDRESS, _REQUIRED),
        "after": _mapping(_BOUND, _ADDRESS, "[$slice.ports[] | .port]"),
    },
    "joint": {
        "unchanged": _mapping(_LOCAL, _BAD_ADDRESS, _OPTIONAL),
        "address_only": _mapping(_LOCAL, _ADDRESS, _OPTIONAL),
        "ports_only": _mapping(_BOUND, _BAD_ADDRESS, "[$slice.ports[]? | .port]"),
        "both": _mapping(_BOUND, _ADDRESS, "[$slice.ports[]? | .port]"),
    },
    "core_v1": {
        "keep_ip": "[.subsets[] | .addresses[].ip]",
        "drop_ip": "[.subsets[] | .addresses[]]",
    },
}


def _compare(rows, expected, *, plain):
    """Compare by endpoint, preserving missing ports and JSON boolean types."""
    counts = {"rows": len(rows), "address_matches": 0, "port_matches": 0, "ready_matches": 0, "complete": 0}
    missing = not rows
    seen = set()
    for row in rows:
        key = row["k"]
        if key in seen or key not in expected:
            raise ValueError("ambiguous synthetic endpoint")
        seen.add(key)
        truth = expected[key]
        ports = row["p"]
        if plain and ports is not None:
            ports = [entry["port"] for entry in ports]
        address_ok = row["a"] == truth["a"]
        ports_ok = ports == truth["p"]
        ready_ok = row["r"] is truth["r"]
        missing |= row["a"] in (None, []) or ports in (None, []) or row["r"] is None
        counts["address_matches"] += address_ok
        counts["port_matches"] += ports_ok
        counts["ready_matches"] += ready_ok
        counts["complete"] += address_ok and ports_ok and ready_ok
    correct = counts["complete"] == len(expected)
    return {"outcome": "correct" if correct else "wrong_empty" if missing else "wrong_value", **counts}


def _diagnostic(process):
    if process.returncode:
        error = process.stderr.decode("utf8").strip()
        if process.returncode == 5 and not process.stdout:
            for category, message in (
                ("jq_index", 'Cannot index string with string "ip"'),
                ("jq_iterate", "Cannot iterate over null (null)"),
            ):
                if re.fullmatch(r"jq: error \(at <stdin>:[0-9]+\): " + re.escape(message), error):
                    return category
        raise ValueError("unexpected jq failure")
    return None


def _result(process, group, expected):
    if diagnostic := _diagnostic(process):
        return {"outcome": "runtime_error", "diagnostic": diagnostic}
    rows = json.loads(process.stdout)
    if process.stderr or not isinstance(rows, list):
        raise ValueError("unexpected jq output")
    if group in ("address_stream", "core_v1"):
        values = ["192.0.2.3"] if group == "core_v1" else [item["a"][0] for item in expected.values()]
        return {"outcome": "correct" if rows == values else "wrong_value", "values": len(rows)}
    return _compare(rows, expected, plain=group == "ports_plain")


def _verified_bytes(path):
    if sys.platform not in _ASSETS:
        raise ValueError("unsupported jq platform")
    return _checked_asset(path, _ASSETS[sys.platform])


def _checked_asset(path, asset):
    name, size, digest = asset
    if path.is_symlink() or not path.is_file() or path.stat().st_size != size:
        raise ValueError("expected the pinned jq executable for this platform")
    binary = path.read_bytes()
    if hashlib.sha256(binary).hexdigest() != digest:
        raise ValueError("unexpected executable digest")
    return name, binary


def _build_bytes(path, expected):
    if expected == _VERSION:
        return _verified_bytes(path)
    if sys.platform == "linux" and expected in _COMPAT:
        return _checked_asset(path, _COMPAT[expected])
    raise ValueError("unsupported jq build")


@contextmanager
def _verified_jq(path, *, expected=_VERSION):
    """Isolate the pinned executable for fixed synthetic controls only."""
    name, binary = _build_bytes(path, expected)
    with tempfile.TemporaryDirectory(prefix="jq-synthetic-") as folder:
        # Execute only the verified bytes, even if the original path changes after hashing.
        exe = Path(folder) / name
        exe.write_bytes(binary)
        if sys.platform == "linux":
            exe.chmod(0o700)
        env = {"HOME": folder, "USERPROFILE": folder}
        if "SystemRoot" in os.environ:
            env["SystemRoot"] = os.environ["SystemRoot"]

        def run(args, data=b""):
            return subprocess.run(
                [str(exe), "-L", folder, *args],
                cwd=folder,
                env=env,
                input=data,
                capture_output=True,
                timeout=5,
                check=False,
                shell=False,
            )

        version = run(["--version"])
        if version.returncode or version.stderr or version.stdout.decode("ascii").strip() != expected:
            raise ValueError("unexpected jq version")
        yield lambda expression, data: run(["-c", expression], data)


def reproduce(path):
    slices, expected, core = _fixtures()
    groups = {}
    with _verified_jq(path) as run:
        for group, arms in _QUERIES.items():
            data = json.dumps(core if group == "core_v1" else slices).encode("ascii") + b"\n"
            groups[group] = {
                label: _result(run(expression, data), group, expected) for label, expression in arms.items()
            }
    return {
        "version": 1,
        "synthetic": True,
        "jq_version": _VERSION,
        "slices": len(slices["items"]),
        "endpoints": len(expected),
        "groups": groups,
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--jq", type=Path, required=True, help="local jq 1.8.1 Windows or Linux AMD64 executable")
    cli.add_argument("--out", type=Path, required=True, help="new JSON file")
    args = cli.parse_args(argv)
    try:
        if args.out.exists() or args.out.is_symlink():
            cli.error("use a new filename")
        result = reproduce(args.jq)
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(json.dumps(result, indent=2, allow_nan=False) + "\n")
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        cli.exit(2, "Cannot verify the pinned jq executable, synthetic controls or output file.\n")
    print(json.dumps({"synthetic": True, "groups": len(result["groups"])}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
