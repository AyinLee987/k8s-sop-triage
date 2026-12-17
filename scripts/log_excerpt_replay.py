"""Compare one cited second screen per investigation using the original visible log bodies only."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_investigation_replay as study
from scripts import log_second_page_replay as source
from scripts import trajectory_cost
from triage import holmes_io, log_excerpt


def _verify(bodies, lines, choices, screen, n, cap):
    indexes = screen.indexes
    source._require(type(indexes) is tuple and tuple(sorted(set(indexes))) == indexes and len(indexes) <= n * 2)
    rendered = []
    for i, j in indexes:
        source._require(type(i) is int and type(j) is int and i in choices and j in choices[i].indexes)
        source._require(0 <= j < len(lines[i]) - n)
        rendered.append(f"[p{i + 1} l{j + 1}] {lines[i][j]}")
    payload = "\n".join(rendered)
    source._require(type(screen.bytes) is int and screen.bytes == len(payload.encode("utf8")) <= cap)
    source._require(type(screen.skipped) is int and screen.skipped >= 0)
    source._require(payload == screen.extract(bodies))
    return indexes


def _score(lines, first, available, indexes, screen, labels):
    # Evaluate the exact original lines. Neither the citation text nor
    # adjacency on a combined screen can provide extra evidence.
    new = study._signals(lines[i][j] for i, j in indexes) - first
    source._require(new <= available)
    raw = sum(len(lines[i][j].encode("utf8")) for i, j in indexes) + max(0, len(indexes) - 1)
    stats = {
        "screens": int(bool(indexes)),
        "types": len(new),
        "hits": int(bool(new)),
        "complete": int(bool(available) and new == available),
        "pages": len({i for i, _ in indexes}),
        "lines": len(indexes),
        "bytes": screen.bytes,
        "citation_bytes": screen.bytes - raw,
        "skipped": screen.skipped,
    }
    for kind in source._KINDS:
        stats[kind] = sum(j in labels[i][kind] for i, j in indexes)
    return stats


def compare(bodies, n, *, cap=4096):
    lines = [b.splitlines() for b in bodies]
    # Derive the common candidate pool and verify the bytes independently.
    choices = {}
    for i, group in enumerate(lines):
        if len(group) <= n:
            continue
        page = source.log_second_page.plan(bodies[i], n, "diverse", byte_cap=cap)
        source._require(len(page.indexes) <= 2 * n and page.bytes <= cap)
        choices[i] = page
    selected = {}
    for mode in log_excerpt.MODES:
        screen = log_excerpt.select(bodies, n, byte_cap=cap, mode=mode)
        indexes = _verify(bodies, lines, choices, screen, n, cap)
        selected[mode] = indexes, screen
    first = study._signals(line for group in lines for line in group[-n:])
    hidden = study._signals(line for group in lines for line in group[:-n]) - first
    available = study._signals(lines[i][j] for i, page in choices.items() for j in page.indexes) - first
    source._require(available <= hidden)
    labels = [source._labels(group)[1] for group in lines]
    counts = {
        "runs": 1,
        "options": len(choices),
        "hidden": len(hidden),
        "in_pool": len(available),
        "with_hidden": int(bool(hidden)),
        "with_available": int(bool(available)),
    }
    for k in source._KINDS:
        counts[k] = sum(
            j < len(group) - n for group, summary in zip(lines, labels, strict=True) for j in summary[k]
        )
    results = {
        mode: _score(lines, first, available, indexes, screen, labels)
        for mode, (indexes, screen) in selected.items()
    }
    base = results["single"]["types"]
    for item in results.values():
        item["gains"] = int(item["types"] > base)
        item["losses"] = int(item["types"] < base)
    return counts, results


def _totals(records):
    totals = Counter()
    tests = {}
    for raw in records:
        pages = [body for _, body in source._pages(raw, totals)]
        for n in source._LIMITS:
            for label, bodies in (("visible", pages), ("reverse", pages[::-1])):
                counts, results = compare(bodies, n)
                group = tests.setdefault(str(n), {}).setdefault(label, {"counts": Counter(), "results": {}})
                group["counts"].update(counts)
                for mode, score in results.items():
                    group["results"].setdefault(mode, Counter()).update(score)
    for group in tests.values():
        source._require(group["visible"]["counts"] == group["reverse"]["counts"])
    return {"version": 1, "byte_cap": 4096, "original": totals, "cohort": tests}


def audit():
    files = trajectory_cost.sources(trajectory_cost.DEFAULT)
    source._require(tuple(p.name for p in files) == trajectory_cost.FILES)
    return _totals(holmes_io.read_response(p) for p in files)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("use a fresh path")
    try:
        data = audit()
        encoded = json.dumps(data, sort_keys=True, indent=2, allow_nan=False) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as file:
            file.write(encoded)
    except (
        OSError,
        TypeError,
        ValueError,
        KeyError,
        AttributeError,
        IndexError,
        OverflowError,
        RecursionError,
    ):
        parser.exit(2, "Could not verify bounded cross-page replay.\n")
    print(json.dumps(data["cohort"]["10"]["visible"]))


if __name__ == "__main__":
    main()
