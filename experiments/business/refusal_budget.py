"""Replay v3 decision sequences under a cap on actual source reads, excluding the initial page."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from experiments.business import refusal_field as field
from experiments.business import refusal_options as options
from triage import holmes_io


def _case(block, origin, arm, limit, reuse):
    if type(limit) is not int or not 0 <= limit <= 6 or type(reuse) is not bool:
        raise ValueError("invalid comparison budget")
    read, keys, issues, pages = field._reader(block, origin, arm, verify_wait=True)
    # A new cache per trial, round, and baseline. Only validated HTTP
    # projections qualify. A slot read of the same rows still requires checking.
    cache = {}
    stats = Counter(reads=0, reused=0, blocked=0, requested=0)

    def observe(name):
        key = keys.get(name)
        http = name != "slot"
        if name != "baseline":
            stats["requested"] += 1
            if reuse and http and key in cache:
                stats["reused"] += 1
                pages[name] = cache[key]
                return pages[name]
            if stats["reads"] >= limit:
                stats["blocked"] += 1
                return None
            stats["reads"] += 1
        page = read(name)
        if http and key and page is not None:
            cache[key] = page
        return page

    base = observe("baseline")
    verdict = "inconclusive"
    pattern = "unknown"
    if base is not None:
        previous = field.policy.investigate(base, observe, extra=3)
        if not issues and not stats["blocked"]:
            verdict = previous["verdict"]
            pattern, _ = options._classify(arm, base, keys, pages, Counter())
    if issues["wrong_exposure"]:
        stats["wrong_exposure"] = 1
    stats["unavailable"] = int(bool(issues))
    return verdict, pattern, stats


def compare(data):
    field._inventory(data)
    by_limit = []
    for cap in range(7):
        groups = {"named": Counter(), "source": Counter()}
        pairs = Counter()
        for idx, block in enumerate(data["trials"]):
            origin = f"{data['batch']}/{data['profile']}/{idx}"
            for arm in options.EXPECTED:
                cases = []
                for name, counts in groups.items():
                    verdict, pattern, fees = _case(block or {}, origin, arm, cap, name == "source")
                    counts.update(fees)
                    counts["cases"] += 1
                    counts["whole"] += int(verdict != "inconclusive")
                    counts["pattern"] += int(pattern != "unknown")
                    counts["different"] += int(
                        verdict not in ("inconclusive", field.policy._EXPECTED[arm])
                        or pattern not in ("unknown", options.EXPECTED[arm])
                    )
                    cases.append((verdict, pattern))
                for k, metric, absent in ((0, "whole", "inconclusive"), (1, "pattern", "unknown")):
                    old, new = cases[0][k], cases[1][k]
                    pairs[metric + "_gain"] += int(old == absent and new != absent)
                    pairs[metric + "_loss"] += int(old != absent and new == absent)
                    pairs[metric + "_changed"] += int(old != new and absent not in (old, new))
        by_limit.append({"limit": cap, **groups, "pairs": pairs})
    return {"profile": data["profile"], "orders": data["orders"], "by_limit": by_limit}


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("trials", type=Path)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args(argv)
    result = compare(holmes_io.read_response(args.trials))
    with args.out.open("x", encoding="utf8", newline="\n") as stream:
        stream.write(json.dumps(result, sort_keys=True, indent=2) + "\n")
    print(
        result["profile"],
        [
            (
                r["limit"],
                r["named"]["reads"],
                r["source"]["reads"],
                r["named"]["pattern"],
                r["source"]["pattern"],
            )
            for r in result["by_limit"]
        ],
    )


if __name__ == "__main__":
    main()
