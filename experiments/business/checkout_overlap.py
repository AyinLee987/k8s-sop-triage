"""How often does order-of-arrival pairing survive deliberate checkout overlap?"""

from __future__ import annotations

import argparse
import json
import subprocess
from collections import Counter, defaultdict
from itertools import permutations
from pathlib import Path

from triage.holmes_io import _same_json

from . import checkout_context as context

_WIDTH = 5
_EVENTS = ("convert", "quote", "convert") * _WIDTH + ("charge",) * _WIDTH


def _require(ok):
    if not ok:
        raise ValueError("inconsistent controlled checkout overlap")


def _candidate_rows(events):
    """Only the observed receiver sequence and within-panel trace equivalence are available.

    Each link is an index into the *full* receiver sequence, not an order
    number. Never choose a payment when a trace has multiple quotes or
    multiple charges. The caller has to establish the single-item shape.
    """
    _require(type(events) is list and len(events) == len(_EVENTS))
    traces = defaultdict(list)
    for i, (method, alias) in enumerate(events):
        _require(method == _EVENTS[i] and type(alias) is int and 1 <= alias <= len(_EVENTS))
        _require(alias in traces or alias == len(traces) + 1)
        traces[alias].append(i)
    payments = [a for m, a in events if m == "charge"]
    last_conversions = [i for i, (m, _) in enumerate(events) if m == "convert" and i % 3 == 2]
    pairs = []
    for alias in payments:
        positions = traces[alias]
        methods = [events[i][0] for i in positions]
        if methods == ["convert", "quote", "convert", "charge"]:
            pairs.append(positions[2])
        else:
            pairs.append(None)
    return {"first": last_conversions, "last": last_conversions[::-1], "trace": pairs}


def _check(rows, forward):
    _require(type(forward) is bool and type(rows) is list)
    design = [(list(p), shared) for p in permutations(range(_WIDTH)) for shared in (False, True)]
    _require(len(rows) == len(design))
    groups = {"independent": Counter(), "shared": Counter()}
    for row, (truth, shared) in zip(rows, design, strict=True):
        _require(type(row) is dict and row.keys() == {"release", "shared", "aliases"})
        aliases = row["aliases"]
        _require(type(aliases) is list and len(aliases) == len(_EVENTS))
        candidates = _candidate_rows(list(zip(_EVENTS, aliases, strict=True)))
        # Only after choosing the candidate rows use the independent barriers
        # to score them and verify both observed receiver projections.
        _require(row["shared"] is shared and _same_json(row["release"], truth))
        quote = aliases[1 : 3 * _WIDTH : 3]
        _require(len(set(quote)) == (1 if shared else _WIDTH))
        _require(aliases[3 * _WIDTH :] == [quote[i] for i in truth])
        conversions = [a for m, a in zip(_EVENTS, aliases, strict=True) if m == "convert"]
        if forward:
            _require(conversions == [a for a in quote for _ in range(2)])
        else:
            _require(len(set(conversions)) == 2 * _WIDTH and not set(conversions).intersection(quote))
        group = groups["shared" if shared else "independent"]
        group.update(panels=1, orders=_WIDTH)
        expected = [3 * i + 2 for i in truth]
        for policy, proposed in candidates.items():
            _require(len(proposed) == _WIDTH)
            group[policy + "_complete"] += int(proposed == expected)
            for seen, want in zip(proposed, expected, strict=True):
                group[policy + "_correct"] += int(seen == want)
                group[policy + "_wrong"] += int(seen is not None and seen != want)
                group[policy + "_unresolved"] += int(seen is None)
    return {key: dict(values) for key, values in groups.items()}


def run(source):
    return {
        "revision": context.upstream.REVISION,
        "in_memory_dependencies": True,
        "width": _WIDTH,
        "original": _check(context._run(source, False, "TestCheckoutOverlap"), False),
        "forwarded": _check(context._run(source, True, "TestCheckoutOverlap"), True),
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--source", type=Path, required=True)
    args = cli.parse_args(argv)
    try:
        result = run(args.source)
    except (ValueError, OSError, RuntimeError, subprocess.TimeoutExpired):
        cli.exit(2, "Could not verify checkout overlap. Check source hashes, Go and the offline cache.\n")
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
