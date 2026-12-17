"""One bounded view per completed FL investigation, after subtracting all first-view signals."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from fractions import Fraction
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from experiments.log_sample import reduced
from scripts import log_second_page_replay as source
from scripts import trajectory_cost
from triage import holmes_io, log_investigation, log_preview, log_severity

_CAP = 4096


def _hint(lines):
    return (log_severity.summarize(lines) or {}).get("hint")


def _freeze(bodies, lines, n):
    options = log_investigation.candidates(bodies, n, byte_cap=_CAP)
    source._require(
        tuple(row.index for row in options) == tuple(i for i, group in enumerate(lines) if len(group) > n)
    )
    for option in options:
        group, page = lines[option.index], option.page
        cutoff = len(group) - n
        source._require(page.first == tuple(range(cutoff, len(group))))
        source._require(
            len(page.indexes) <= 2 * n
            and tuple(sorted(set(page.indexes))) == page.indexes
            and all(type(i) is int and 0 <= i < cutoff for i in page.indexes)
        )
        output = "\n".join(group[i] for i in page.indexes)
        source._require(output == page.extract(bodies[option.index]))
        source._require(type(page.bytes) is int and page.bytes == len(output.encode("utf8")) <= _CAP)
    pages = {row.index: row.page for row in options if row.page.indexes}
    # Apply identical eligibility to every policy. A long first candidate
    # can make the entire follow-up impossible under the byte cap.
    sizes = [len(group) - n if i in pages else 0 for i, group in enumerate(lines)]
    visible = [_hint(group[-n:]) for group in lines]
    hidden = [_hint(group[:-n]) for group in lines]
    choices = reduced.rank(sizes, hidden)
    choices["visible"] = reduced.rank(sizes, visible)["severity"]
    winners = log_investigation.preferred(options)
    choices["shapes"] = tuple(v.index for v in winners)
    source._require(tuple(pages) == choices["random"])
    return choices, pages


def _signals(lines):
    return {signal for line in lines for signal in log_preview.log_signals(line)}


def evaluate(bodies, n):
    lines = [body.splitlines() for body in bodies]
    choices, pages = _freeze(bodies, lines, n)
    # Scoring starts only after all candidates, choices and ties were frozen.
    initial = _signals(line for group in lines for line in group[-n:])
    possible = _signals(line for group in lines for line in group[:-n]) - initial
    costs = {i: p.bytes for i, p in pages.items()}
    novel = {i: _signals(p.extract(bodies[i]).splitlines()) - initial for i, p in pages.items()}
    union = set().union(*novel.values())
    source._require(union <= possible)
    best = max((len(v) for v in novel.values()), default=0)
    counts = {
        "runs": 1,
        "pages": len(lines),
        "options": len(pages),
        "blocked": sum(len(group) > n for group in lines) - len(pages),
        "with_options": int(bool(pages)),
        "initial": len(initial),
        "hidden": len(possible),
        "with_hidden": int(bool(possible)),
        "reachable": len(union),
        "best_one": best,
        "with_reachable": int(bool(best)),
    }
    results = {}
    for name, selected in choices.items():

        def mean(values, selected=selected):
            return Fraction(sum(values[i] for i in selected), len(selected) or 1)

        results[name] = {
            "actions": int(bool(selected)),
            "ties": int(len(selected) > 1),
            "hits": mean({i: int(bool(v)) for i, v in novel.items()}),
            "types": mean({i: len(v) for i, v in novel.items()}),
            "bytes": mean(costs),
        }
    return counts, results


def _totals(records):
    summary = {}
    totals = Counter()
    for raw in records:
        bodies = [body for _, body in source._pages(raw, totals)]
        for n in source._LIMITS:
            counts, results = evaluate(bodies, n)
            batch = summary.setdefault(str(n), {"counts": Counter(), "results": {}})
            batch["counts"].update(counts)
            for k, r in results.items():
                batch["results"].setdefault(k, Counter()).update(r)
    for batch in summary.values():
        for scores in batch["results"].values():
            for k, v in scores.items():
                if isinstance(v, Fraction):
                    scores[k] = str(v)
    return {"version": 1, "bytes": _CAP, "original": totals, "cohort": summary}


def audit():
    files = trajectory_cost.sources(trajectory_cost.DEFAULT)
    source._require(tuple(p.name for p in files) == trajectory_cost.FILES)
    return _totals(holmes_io.read_response(p) for p in files)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("use a new path")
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
        parser.exit(2, "Could not verify the one-page study.\n")
    print(json.dumps(data["cohort"]["10"]))


if __name__ == "__main__":
    main()
