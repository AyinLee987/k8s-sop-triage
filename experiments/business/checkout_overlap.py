"""How often does order-of-arrival pairing survive deliberate checkout overlap?"""

from __future__ import annotations

import argparse
import json
import subprocess
from collections import Counter, defaultdict
from itertools import combinations, permutations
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


def _by_order(aliases, owners):
    """Use only common checkout ancestors. Never assign an unattached event by elimination."""
    _require(type(owners) is list and len(owners) == len(_EVENTS))
    groups = defaultdict(list)
    for index, owner in enumerate(owners):
        _require(type(owner) is int and 0 <= owner <= _WIDTH)
        if owner:
            groups[owner].append(index)
    matches = {}
    for positions in groups.values():
        if [_EVENTS[i] for i in positions] != ["convert", "quote", "convert", "charge"]:
            continue
        if len({aliases[i] for i in positions}) != 1:
            continue
        matches[positions[-1]] = positions[2]
    return [matches.get(i) for i in range(3 * _WIDTH, 4 * _WIDTH)]


def _check(rows, forward, *, lineage=False):
    _require(type(forward) is bool and type(rows) is list)
    design = [(list(p), shared) for p in permutations(range(_WIDTH)) for shared in (False, True)]
    _require(len(rows) == len(design))
    groups = {"independent": Counter(), "shared": Counter()}
    for row, (truth, shared) in zip(rows, design, strict=True):
        fields = {"release", "shared", "aliases"}
        if lineage:
            fields.add("orders")
        _require(type(row) is dict and row.keys() == fields)
        aliases = row["aliases"]
        _require(type(aliases) is list and len(aliases) == len(_EVENTS))
        candidates = _candidate_rows(list(zip(_EVENTS, aliases, strict=True)))
        if lineage:
            owners = row["orders"]
            candidates["ancestor"] = _by_order(aliases, owners)
        # Only after choosing the candidate rows use the independent barriers
        # to score them and verify both observed receiver projections.
        _require(row["shared"] is shared and _same_json(row["release"], truth))
        quote = aliases[1 : 3 * _WIDTH : 3]
        _require(len(set(quote)) == (1 if shared else _WIDTH))
        _require(Counter(aliases[3 * _WIDTH :]) == Counter(quote))
        conversions = [a for m, a in zip(_EVENTS, aliases, strict=True) if m == "convert"]
        if forward:
            _require(conversions == [a for a in quote for _ in range(2)])
        else:
            _require(len(set(conversions)) == 2 * _WIDTH and not set(conversions).intersection(quote))
        group = groups["shared" if shared else "independent"]
        group.update(panels=1, orders=_WIDTH)
        if lineage:
            expected_owners = []
            for k in range(1, _WIDTH + 1):
                expected_owners.extend([k, k, k] if forward else [0, k, 0])
            _require(owners[: 3 * _WIDTH] == expected_owners)
            payments = owners[3 * _WIDTH :]
            _require(sorted(payments) == list(range(1, _WIDTH + 1)))
            if forward:
                # Same complete capture. Suppress each parent reference in turn;
                # a missing parent must never be inferred from the schedule.
                for index, owner in enumerate(owners):
                    obscured = owners.copy()
                    obscured[index] = 0
                    seen = _by_order(aliases, obscured)
                    prior = candidates["ancestor"]
                    _require(seen == [None if k == owner else p for k, p in zip(payments, prior, strict=True)])
                    group.update(
                        missing_parent_controls=1,
                        held=sum(x is None and y is not None for x, y in zip(seen, prior, strict=True)),
                        retained=sum(x is not None for x in seen),
                    )
        expected = [3 * i + 2 for i in truth]
        for policy, proposed in candidates.items():
            _require(len(proposed) == _WIDTH)
            group[policy + "_complete"] += int(proposed == expected)
            for seen, want in zip(proposed, expected, strict=True):
                group[policy + "_correct"] += int(seen == want)
                group[policy + "_wrong"] += int(seen is not None and seen != want)
                group[policy + "_unresolved"] += int(seen is None)
    return {key: dict(values) for key, values in groups.items()}


def _exchange(rows):
    """Perturb only the last five projected parent references after the real capture."""
    original = _check(rows, True, lineage=True)
    metrics = {"independent": Counter(), "shared": Counter()}
    for i, j in combinations(range(3 * _WIDTH, 4 * _WIDTH), 2):
        varied = []
        for row in rows:
            projection = row["orders"].copy()
            projection[i], projection[j] = projection[j], projection[i]
            varied.append({**row, "orders": projection})
        for family, results in _check(varied, True, lineage=True).items():
            for key, value in results.items():
                if key.startswith(("first_", "last_", "trace_")):
                    _require(value == original[family][key])
            metrics[family].update(
                panels=results["panels"],
                orders=results["orders"],
                correct=results["ancestor_correct"],
                wrong=results["ancestor_wrong"],
                unresolved=results["ancestor_unresolved"],
            )
    return {k: dict(v) for k, v in metrics.items()}


def exchanges(source):
    rows = context._run(source, True, "TestCheckoutLineage")
    return {"revision": context.upstream.REVISION, "synthetic_swaps": True, "groups": _exchange(rows)}


def run(source, *, lineage=False):
    probe = "TestCheckoutLineage" if lineage else "TestCheckoutOverlap"
    return {
        "revision": context.upstream.REVISION,
        "in_memory_dependencies": True,
        "width": _WIDTH,
        "original": _check(context._run(source, False, probe), False, lineage=lineage),
        "forwarded": _check(context._run(source, True, probe), True, lineage=lineage),
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--source", type=Path, required=True)
    modes = cli.add_mutually_exclusive_group()
    modes.add_argument("--lineage", action="store_true", help="compare the checkout parent span of each RPC")
    modes.add_argument(
        "--exchange", action="store_true", help="score swapped payment ancestry on a fixed capture"
    )
    args = cli.parse_args(argv)
    try:
        result = exchanges(args.source) if args.exchange else run(args.source, lineage=args.lineage)
    except (ValueError, OSError, RuntimeError, subprocess.TimeoutExpired):
        cli.exit(2, "Could not verify checkout overlap. Check source hashes, Go and the offline cache.\n")
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
