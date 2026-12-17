"""Reuse checked refusal comparisons and measure the marginal value of each extra page."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from scripts.trajectory_review import write
from triage import holmes_io, refusal_residual

from . import refusal_analysis as previous
from . import refusal_owner as lab

_EXPECTED = {**lab.EXPECTED, "H110": "background_sufficient", "H111": "background_and_other"}


def _reader(block, arm):
    old = previous._reader(block[arm], lab.controls(block, arm))

    def read(name):
        if name not in ("release_background", "release_and_other"):
            return old(name)
        if arm not in ("H110", "H111"):
            raise ValueError("unexpected follow-up on a resolved wave")
        # Remove the independent holder. Preserve the rejection wait in
        # both comparisons and only shorten the successful work in the second.
        key = "H0" + arm[2:] if name == "release_background" else "H010"
        return previous._http(block[key])

    return read


def investigate(base, read, *, extra=3):
    if type(extra) is not int or not 0 <= extra <= 3:
        raise ValueError("invalid additional read budget")
    cache = {}

    def observe(name):
        if name not in cache:
            cache[name] = read(name)
        return cache[name]

    history = previous.investigate(base, observe)
    answer = history[-1]["verdict"] if history else "inconclusive"
    cost = len(cache)
    if answer == "inconclusive" and history and history[-1]["reason"] == "residual_slow":
        lab._require(list(cache) == ["short_refusal", "short_other", "short_both"])
        more = refusal_residual.review(base, observe, budget=cost + extra)
        lab._require(more["queries"] == list(cache))
        answer = more["verdict"]
    return {"verdict": answer, "reads": list(cache), "extra": len(cache) - cost}


def compare(data):
    lab.check(data)
    costs = [Counter() for _ in range(4)]
    for block in data["trials"]:
        for arm, expected in _EXPECTED.items():
            base = previous._http(block[arm])
            last = None
            for budget, summary in enumerate(costs):
                result = investigate(base, _reader(block, arm), extra=budget)
                if last:
                    old = last["reads"]
                    lab._require(result["reads"][: len(old)] == old)
                    if last["verdict"] != "inconclusive":
                        lab._require(last == result)
                last = result
                correct = result["verdict"] == expected
                lab._require(result["extra"] <= budget)
                summary["cases"] += 1
                summary["correct"] += correct
                summary["unknown"] += result["verdict"] == "inconclusive"
                summary["unsupported"] += not correct and result["verdict"] != "inconclusive"
                summary["reads"] += len(result["reads"])
                summary["added"] += result["extra"]
    return {"version": 1, "orders": data["orders"], "by_extra_budget": [dict(x) for x in costs]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("trials", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    result = compare(holmes_io.read_response(args.trials))
    write(args.out, result)
    print(json.dumps(result["by_extra_budget"]))


if __name__ == "__main__":
    main()
