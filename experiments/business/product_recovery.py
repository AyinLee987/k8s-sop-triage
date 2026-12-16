"""Cross two pinned product batches while keeping simulated user completions fixed."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

from triage.business_probe import DEFAULT_PRODUCT
from triage.holmes_io import parse_json, parse_object, read_payload, read_response
from triage.product_recovery import Window, compare

from . import upstream
from .catalog_path import product_recovery_capture
from .product_check import _CASES, _SESSION

_SESSIONS = {"before": _SESSION, "after": "b05e0001-1234-4000-a222-000000000001"}


def _with_users(window, phase, status, homes=27):
    """A counter control only. No estimated request rate or elapsed time."""
    seconds, fraction = divmod(window.start_ns, 10**9)
    date = datetime(1970, 1, 1) + timedelta(seconds=seconds)
    stamp = f"{date.isoformat()}.{fraction:09d}Z"
    routes = [("/", 200)] * homes + [("/cart/checkout", 200)] * 2 + [("/product/" + DEFAULT_PRODUCT, status)]
    records = []
    for i, (path, code) in enumerate(routes):
        item = {
            "message": "request complete",
            "timestamp": stamp,
            "session": "simulated-shopper",
            "http.req.id": f"simulated-{phase}-{i}",
            "http.req.method": "POST" if path == "/cart/checkout" else "GET",
            "http.req.path": path,
            "http.resp.took_ms": 0,
            "http.resp.status": code,
        }
        records.append(json.dumps(item).encode() + b"\n")
    return replace(window, logs=b"".join(records) + window.logs)


def _batch(directory, phase, bounds, seen):
    captures = {}
    folder = directory / phase
    rows = parse_json(read_payload(folder / "index.json"))
    if [row["case"] for row in rows] != list(_CASES):
        raise ValueError("unexpected product recovery cases")
    for row in rows:
        label = row["case"]
        logs = read_payload(folder / (label + ".jsonl"))
        requests = set()
        for line in logs.splitlines():
            key = parse_object(line).get("http.req.id")
            if not isinstance(key, str) or not key:
                raise ValueError("missing product request")
            requests.add(key)
        if len(requests) != 1 or requests & seen:
            raise ValueError("expected independent product requests")
        seen.update(requests)
        # No label, RPC trace or expected outcome goes to the reviewer.
        capture = Window(
            start_ns=bounds["start_ns"],
            stop_ns=bounds["stop_ns"],
            session=_SESSIONS[phase],
            http_status=row["http_status"],
            body=read_payload(folder / (label + ".html")),
            logs=logs,
        )
        captures[label] = capture
    return captures


def _check_controls(before, after):
    # Hold the probe pair constant. Vary only the user stream and test both
    # recovery gates, including the already-healthy baseline.
    a, b = before["five"], after["duplicate"]
    controls = {}
    for case, initial, final, homes, expected in (
        ("already_healthy", 200, 200, 27, (True, True, True)),
        ("short_by_one", 503, 200, 26, (False, False, False)),
        ("ongoing_503", 503, 503, 27, (False, False, False)),
    ):
        result = compare(_with_users(a, "before", initial), _with_users(b, "after", final, homes))
        http = result["http"]
        if (
            result["transition"] != "regressed"
            or http is None
            or http["after_requests"] != homes + 3
            or (http["before_recovered"], http["after_recovered"], http["improved"]) != expected
            or result["after_disagreement"] is not expected[1]
        ):
            raise ValueError("user controls displaced the product comparison")
        controls[case] = http
    return controls


def measure(directory: Path) -> dict:
    """Use only the temporary Go output. Return fixed case names, codes and counts."""
    bounds = read_response(directory / "windows.json")
    seen = set()
    before, after = (_batch(directory, phase, bounds[phase], seen) for phase in ("before", "after"))
    http = {
        "before_requests": 30,
        "after_requests": 30,
        "before_recovered": False,
        "after_recovered": True,
        "improved": True,
    }
    matrix = {}
    pages = {}
    first = {k: _with_users(v, "before", 503) for k, v in before.items()}
    second = {k: _with_users(v, "after", 200) for k, v in after.items()}
    for left, prior in first.items():
        matrix[left] = {}
        for right, current in second.items():
            result = compare(prior, current)
            if result["http"] != http:
                raise ValueError("product probe contaminated user recovery")
            for label, page in ((left, result["before"]), (right, result["after"])):
                if (page["status"], page["stage"]) != _CASES[label] or pages.setdefault(label, page) != page:
                    raise ValueError("unexpected product review")
            expected = {"violation": True, "ok": False, "failed": None}[_CASES[right][0]]
            if result["after_disagreement"] is not expected:
                raise ValueError("unexpected disagreement")
            matrix[left][right] = result["transition"]
    transitions = Counter(value for row in matrix.values() for value in row.values())
    if transitions != {"persistent": 36, "restored": 6, "regressed": 6, "stable": 1, "unknown": 15}:
        raise ValueError("unexpected product transitions")
    return {
        "revision": upstream.REVISION,
        "user_traffic": "synthetic_completions",
        "expected_cards": 4,
        "distinct_product_requests": len(seen),
        "pairs": sum(transitions.values()),
        "http": http,
        "after_cases": dict(Counter(page["status"] for page in pages.values())),
        "transitions": dict(transitions),
        "pages": pages,
        "matrix": matrix,
        "user_controls": _check_controls(before, after),
    }


def run(source: Path):
    with product_recovery_capture(source) as directory:
        return measure(directory)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path, help="pinned repository root or src")
    args = parser.parse_args()
    print(json.dumps(run(args.source), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
