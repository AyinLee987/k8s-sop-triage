"""Replay linked quote observations with and without independently measured returns."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from itertools import chain, combinations
from pathlib import Path

from triage import quote_receiver
from triage.holmes_io import _same_json

from . import cart_connection, cart_returns, upstream

_OPTIONAL = ("registered", "intercepted", "handled", "method_return", "dispatch_return", "inner_client")
_EVENTS = {
    "handler": ["method_return"],
    "interceptor": ["without_method"],
    "after": ["method_to_dispatch"],
    "client": ["after_inner_client"],
    "payment": [],
    "recommendation": [],
    "ok": [],
}
_REACH = {
    "payment": "unregistered",
    "recommendation": "unregistered",
    "interceptor": "interceptor_only",
    "handler": "method",
    "after": "method",
    "client": "method",
    "ok": "method",
}


def _require(ok):
    if not ok:
        raise ValueError("unverified quote review")


def project(row, *, bound, single, legacy=False):
    """Project one in-memory fixture record, never combine rows or infer pairing.

    Both Go probes check linkage before anonymizing. Only immediate, validated
    output of those probes has this contract. An anonymous file cannot prove it.
    """
    observed = [r["status"] for r in row["rpcs"] if r["method"] == "GetQuote"]
    _require(len(observed) == 1)
    view = {
        "bound": bound,
        "single": single,
        "tap": row["streams" if legacy else "tap"],
        "registered": row["registered"],
        "intercepted": row["admitted" if legacy else "intercepted"],
        "handled": row["entered" if legacy else "handled"],
        "caller": observed[0],
    }
    for field, counter in (
        ("method_return", "handled"),
        ("dispatch_return", "intercepted"),
        ("inner_client", None),
    ):
        code = None if legacy else row[field]
        if code == "":
            _require(counter is not None and type(view[counter]) is int and view[counter] == 0)
            code = None
        view[field] = code
    return view


def _masked(views):
    records = []
    for width in range(len(_OPTIONAL) + 1):
        for removed in combinations(_OPTIONAL, width):
            notes = [quote_receiver.review({**v, **dict.fromkeys(removed)}) for v in views]
            _require(all(n is not None for n in notes))
            records.append((removed, notes))
    return records


def measure(panel, sequences):
    # Check the Go contracts separately from the decision function. No
    # expected events, source indices or trial names are passed to review().
    cart_returns.measure(panel)
    cart_connection.measure(sequences)
    views = [project(row, bound=True, single=True) for row in panel]
    older = [project(row, bound=True, single=True, legacy=True) for row in chain.from_iterable(sequences)]
    masked = _masked(views)
    notes = masked[0][1]
    prior = [quote_receiver.review(v) for v in older]
    rejected = [
        quote_receiver.review({**v, field: value})
        for v in (*views, *older)
        for field, value in (("bound", False), ("single", False), ("tap", None), ("tap", 2))
    ]
    _require(all(n is None for n in rejected))
    _require(all(n is not None and not n["events"] for n in prior))
    # Compare to independent control labels only after advice is frozen.
    names = [r["case"] for r in panel]
    for name, note in zip(names, notes, strict=True):
        _require(note["events"] == _EVENTS[name] and note["reach"] == _REACH[name])
    failed = [n for n in prior if n["caller"] == "Unimplemented"]
    legacy = Counter(n["reach"] for n in failed)
    _require(legacy == {"unregistered": 11, "interceptor_only": 3, "method": 3})

    omissions = []
    false_events = 0
    for removed, reviewed in masked:
        unexpected = sum(
            len(set(n["events"]) - set(_EVENTS[name])) for name, n in zip(names, reviewed, strict=True)
        )
        false_events += unexpected
        if len(removed) <= 1:
            omissions.append(
                {
                    "hidden": list(removed),
                    "localized_changes_or_returns": sum(bool(n["events"]) for n in reviewed),
                    "verified_other_receiver": sum(n["reach"] == "unregistered" for n in reviewed),
                }
            )
    _require(false_events == 0)
    return {
        "summary": {
            "requests": len(views),
            "failures": sum(n["caller"] == "Unimplemented" for n in notes),
            "verified_other_receiver": sum(n["reach"] == "unregistered" for n in notes),
            "localized_changes_or_returns": sum(bool(n["events"]) for n in notes),
            "legacy_requests": len(prior),
            "legacy_failures": len(failed),
            "legacy_method_entered_without_returns": legacy["method"],
            "legacy_attributed_returns": sum(bool(n["events"]) for n in prior),
            "mask_checks_including_full": len(masked) * len(views),
            "unexpected_events": false_events,
            "rejected_scope_checks": len(rejected),
        },
        "legacy_failure_reach": dict(sorted(legacy.items())),
        "omissions": omissions,
        "decisions": {name: note for name, note in sorted(zip(names, notes, strict=True))},
    }


def run(source, repeats=1):
    _require(type(repeats) is int and 1 <= repeats <= 20)
    result = None
    for _ in range(repeats):
        current = measure(cart_returns.capture(source), cart_connection.capture(source))
        _require(result is None or _same_json(result, current))
        result = current
    return {"version": 1, "synthetic": True, "revision": upstream.REVISION, "repeats": repeats, **result}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--repeats", type=int, default=1)
    args = parser.parse_args(argv)
    try:
        _require(not args.out.exists() and not args.out.is_symlink())
        report = run(args.source, args.repeats)
        text = json.dumps(report, ensure_ascii=True, allow_nan=False, indent=2) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as f:
            f.write(text)
    except Exception:  # noqa: BLE001 - keep fixture details private
        parser.exit(2, "Cannot verify the isolated quote review or write the report.\n")
    print(json.dumps(report["summary"]))


if __name__ == "__main__":
    main()
