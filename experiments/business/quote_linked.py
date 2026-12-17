"""Fresh, jointly captured GetQuote receiver and frontend observations.

The Go test checks private request identity and uniqueness before writing
a single anonymous panel. Never reconstruct that linkage from saved rows.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from triage import holmes_io

from . import cart_filter, cart_returns, catalog_path, upstream

_TEST = "TestQuoteLinked"


def _require(ok):
    if not ok:
        raise ValueError("invalid linked quote observation")


def _check_success(lines, failed):
    # Same three background failures, then two ordinary successful carts.
    # The formatter assigns time by tape position and ID by request position.
    _require(len(lines) == 18 and lines[:12] == failed[:12])
    for i in range(12, 18):
        expected = holmes_io.parse_object(failed[16 + (i - 12) % 3])
        expected["http.req.id"] = "example-4" if i < 15 else "example-5"
        expected["timestamp"] = holmes_io.parse_object(failed[i])["timestamp"]
        _require(holmes_io._same_json(holmes_io.parse_object(lines[i]), expected))


def _compatible(reference, older):
    """Only 500 body lengths may vary between two different Go test stacks."""
    cart_filter._check(older)
    for current, prior in zip(reference, older, strict=True):
        a = holmes_io.parse_object(current)
        b = holmes_io.parse_object(prior)
        if a.get("http.resp.status") == 500:
            for obj in (a, b):
                size = obj.pop("http.resp.bytes", None)
                _require(type(size) is int and size > 0)
            _require(holmes_io._same_json(a, b))
        else:
            _require(current == prior)


def _validate(rows, older):
    """Check the shape and controls. Only the Go capture can prove linkage."""
    _require(type(rows) is list and len(rows) == 7)
    for row in rows:
        _require(type(row) is dict and row.keys() == {"lines", "observation"})
        _require(type(row["lines"]) is list and all(type(line) is str for line in row["lines"]))
    cart_returns.measure([row["observation"] for row in rows])
    failures = [row for row in rows if row["observation"]["http"] == 500]
    _require(len(failures) == 6)
    (success,) = [row for row in rows if row["observation"]["http"] == 200]
    reference = failures[0]["lines"]
    cart_filter._check(reference)
    for row in failures:
        _require(row["lines"] == reference)
        _require(holmes_io.parse_object(row["lines"][14])["error"] == row["observation"]["error"])
    _check_success(success["lines"], reference)

    # The legacy error HTML includes the Go stack. None of its records
    # supplies a frontend, receiver, or binding to the returned envelopes.
    _compatible(reference, older)


def capture(source):
    """Return seven freshly bound observations. Do not join anonymous panels."""
    with catalog_path._run_fixture(source, _TEST) as (_, proc):
        rows = catalog_path._read_result(proc, _TEST, "QUOTE_LINKED ")
    _validate(rows, cart_filter.capture(source))
    return rows


def run(source, repeats=1):
    _require(type(repeats) is int and 1 <= repeats <= 20)
    first = capture(source)
    for _ in range(repeats - 1):
        _require(holmes_io._same_json(first, capture(source)))
    failed = [row["lines"] for row in first if row["observation"]["http"] == 500]
    summary = {
        "bound_quotes": len(first),
        "cart_requests": sum(
            holmes_io.parse_object(line)["message"] == "request started"
            for row in first
            for line in row["lines"]
        ),
        "failures": len(failed),
        "distinct_failure_pages": len({tuple(lines) for lines in failed}),
        "lines_per_failure": len(failed[0]),
        "lines_per_success": next(len(r["lines"]) for r in first if r["observation"]["http"] == 200),
    }
    return {
        "version": 1,
        "synthetic": True,
        "revision": upstream.REVISION,
        "repeats": repeats,
        "per_round": summary,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--repeats", type=int, default=1)
    args = parser.parse_args(argv)
    try:
        _require(not args.out.exists() and not args.out.is_symlink())
        report = run(args.source, args.repeats)
        wire = json.dumps(report, allow_nan=False, indent=2) + "\n"
        with args.out.open("x", encoding="utf-8", newline="\n") as f:
            f.write(wire)
    except Exception:  # noqa: BLE001 - do not echo logs or local build paths
        parser.exit(1, "Cannot verify the linked trials or write the report.\n")
    print(json.dumps(report["per_round"]))


if __name__ == "__main__":
    main()
