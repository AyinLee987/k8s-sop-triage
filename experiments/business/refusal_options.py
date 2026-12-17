"""Compare majority responses on v3 controls. Keep the original whole-wave verdict separate."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from experiments.business import refusal_field as field
from triage import holmes_io, refusal_options

EXPECTED = {
    "G011": "other_single",
    "G110": "refusal_without_alternative",
    "G111": "joint_only",
    "H110": "background_without_alternative",
    "H111": "background_joint",
}
_WITHOUT = {"refusal_without_alternative", "background_without_alternative"}


def _case(block, origin, arm):
    read, keys, issues, pages = field._reader(block, origin, arm)
    base = read("baseline")
    counts = Counter(
        cases=1,
        whole=0,
        reads=0,
        wrong_exposure=0,
        repeated=0,
        named_patterns=0,
        proposed_extra=0,
        same_source_extra=0,
        partial_classified=0,
    )

    def hold():
        return "unknown", counts

    if base is None:
        return hold()
    previous = field.policy.investigate(base, read, extra=3)
    counts["reads"] = len(previous["reads"])
    counts["whole"] = int(previous["verdict"] != "inconclusive")
    if issues:
        return hold()
    return _classify(block, arm, base, keys, pages, counts)


def _classify(block, arm, base, keys, pages, counts):
    def hold():
        return "unknown", counts

    pages = {name: value for name, value in pages.items() if name != "baseline"}
    by_name = refusal_options.inspect(base, pages, independent_wait=True)
    counts["named_patterns"] = int(by_name["pattern"] != "unknown")
    if name := by_name["next"]:
        counts["proposed_extra"] = 1
        counts["same_source_extra"] = int(keys[name] in {arm, *(keys[x] for x in pages)})

    # Examine only previously authenticated, already read HTTP pages.
    # A control can resolve to the baseline, or another treatment already seen.
    active = keys["short_other"] != arm
    distinct = {}
    known = set()
    for action in ("baseline", *pages):
        key = keys[action]
        expected_wait = active and action in ("baseline", "short_refusal", "release_background")
        if any((r["own_us"] > 0) != expected_wait for r in block[key]["rows"][1:]):
            counts["wrong_exposure"] = 1
            return hold()
        if key in known:
            counts["repeated"] += 1
        elif action != "baseline":
            distinct[action] = pages[action]
        known.add(key)
    result = refusal_options.inspect(base, distinct, independent_wait=active)
    if result["pattern"] != "unknown":
        counts["partial_classified"] = int(any(row["fast"] == 2 for row in result["responses"].values()))
    return result["pattern"], counts


def compare(data):
    field._inventory(data)
    counts, patterns = Counter(), Counter()
    for idx, block in enumerate(data["trials"]):
        origin = f"{data['batch']}/{data['profile']}/{idx}"
        for arm, expected in EXPECTED.items():
            pattern, stats = _case(block or {}, origin, arm)
            counts.update(stats)
            patterns[pattern] += 1
            counts["unknown"] += pattern == "unknown"
            counts["without_alternative"] += pattern in _WITHOUT
            counts["as_designed"] += pattern == expected
            counts["different"] += pattern not in (expected, "unknown")
    return {
        "profile": data["profile"],
        "orders": data["orders"],
        "counts": dict(counts),
        "patterns": dict(patterns),
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("trials", type=Path)
    cli.add_argument("--out", required=True, type=Path)
    args = cli.parse_args(argv)
    result = compare(holmes_io.read_response(args.trials))
    with args.out.open("x", encoding="utf8", newline="\n") as stream:
        stream.write(json.dumps(result, sort_keys=True, indent=2) + "\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
