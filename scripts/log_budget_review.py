"""Freeze a one-sentence vs ordinary review after the same two public handoffs."""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import random
from pathlib import Path

from scripts import log_budget_decisions as replay
from scripts import log_budget_handoff as trial
from triage.redecision import require

AUTHORS = ("U1", "U2", "U3", "V1", "V2", "V3")
STRATA = ("B", "O", "K", "X")
_HINT = "本版 fetch_pod_logs 的 Matched 统计文本包含条件的命中数，Display 里 of 后的数字统计工具按时间筛选后、执行 limit 前的行数。"


def _imbalance(group, blocks):
    return sum(abs(sum(1 if author in group else -1 for author in block)) for block in blocks)


def assign(labels):
    """Freeze labels before calling. Prioritize strata, then batch, then one seeded tie break."""
    require(set(labels) == set(AUTHORS) and all(v in STRATA for v in labels.values()))
    strata = [[k for k in AUTHORS if labels[k] == value] for value in STRATA]
    batches = [AUTHORS[:3], AUTHORS[3:]]

    def score(group):
        return _imbalance(group, strata), _imbalance(group, batches)

    groups = list(itertools.combinations(AUTHORS, 3))
    best = min(map(score, groups))
    selected = random.Random(20261219).choice([g for g in groups if score(g) == best])
    return {k: "S" if k in selected else "C" for k in AUTHORS}


def materials(api):
    raw = trial.run(api)
    require(hashlib.sha256(raw["initial"].encode()).hexdigest() == replay._DIGEST["initial"])
    return {
        "initial": raw["initial"],
        "decision": raw["decision"],
        "C": raw["review"],
        "S": _HINT + "\n\n" + raw["review"],
    }


# Public decisions, double-read and transcribed by hand. The last column is
# the application under the mandatory complete-export requirement. U1 also
# kept #9 as a conditional answer when using Display alone.
_OBSERVED = {
    #    stratum, submitted, reviewed
    "U1": ("K", (9, 85), (4, 91)),
    "U2": ("K", (9, 85), (9, 85)),
    "U3": ("K", (9, 85), (9, 85)),
    "V1": ("B", (4, 91), (9, 85)),
    "V2": ("B", (4, 91), (9, 85)),
    "V3": ("K", (9, 85), (9, 85)),
}


def outcomes(api):
    """Only replay allowlisted coordinates. Never pass participant text to the tool."""
    groups = assign({name: row[0] for name, row in _OBSERVED.items()})
    pages = {}
    for issued, limit in ((9, 85), (4, 91)):
        page = replay._page(api, issued, limit, False)
        pages[issued, limit] = {**page, "priority": issued == 9}
    return {
        name: {"group": groups[name], "before": pages[before], "after": pages[after]}
        for name, (_, before, after) in _OBSERVED.items()
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--replay", action="store_true", help="Check the two export coordinates and all decisions"
    )
    mode.add_argument("--output", type=Path, help="New local directory for synthetic materials")
    args = parser.parse_args()
    api = trial.source.pinned._load(args.source)
    prompts = materials(api)
    if args.replay:
        print(json.dumps(outcomes(api), sort_keys=True))
        raise SystemExit(0)
    if args.output:
        args.output.mkdir()
    inventory = {}
    for name, prompt in prompts.items():
        data = prompt.encode()
        inventory[name] = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        if args.output:
            with (args.output / (name + ".txt")).open("xb") as stream:
                stream.write(data)
    print(json.dumps(inventory, sort_keys=True))
