"""Create two public proposition lists from approved constants. Never send a local review report."""

from __future__ import annotations

import argparse
import json
import random
import re
import secrets
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import wording_claims, wording_controls
from scripts.trajectory_review import write
from triage.holmes_io import read_response
from triage.reviewer import digest

PAIRS = (("limited80", "limited60"), ("median", "redirect"), ("card", "burst"))
LABELS = ("supported", "contradicted", "unproven")
TASK = (
    "各题互相独立。只根据本题所给证据判断整个命题，数值百分比按显示精度四舍五入。"
    "整句有证据支持选 supported。至少一项与给定事实或可复算数字直接矛盾选 contradicted。"
    "没有直接矛盾但仍有一项证据不足选 unproven。谨慎措辞不改变可直接核实的数字。"
    "明确说某项事实尚无法核实时，判断这种限定是否合理。按顺序返回每题一个标签。"
)


def _require(ok):
    if not ok:
        raise ValueError("invalid local wording trial")


def _plan(seed):
    _require(isinstance(seed, str) and re.fullmatch("[a-f0-9]{32}", seed))
    rng = random.Random(seed)  # Reproducible order only. Access is controlled separately.
    order = list(wording_controls.controls())
    rows = [[], []]
    for pair in PAIRS:
        left = rng.randrange(2)
        for j, name in enumerate(pair):
            for r in (0, 1):
                rows[r].append((name, (left + j + r) % 2))
    for row in rows:
        row.extend((name, None) for name in order)
        rng.shuffle(row)
    return rows


def _render(plan):
    items = []
    controls = wording_controls.controls()
    for name, version in plan:
        if version is None:
            evidence, claim, _ = controls[name]
        else:
            evidence, before, after = wording_claims.CLAIMS[name]
            claim = (before, after)[version]
        items.append({"evidence": evidence, "claim": claim})
    return {"task": TASK, "items": items}


def prepare(batch, out):
    _require(wording_claims.verify(batch) == 6)
    seed = secrets.token_hex(16)
    plans = _plan(seed)
    out.mkdir(parents=True, exist_ok=False)
    write(out / "private.json", {"seed": seed})
    for i, plan in enumerate(plans, 1):
        packet = _render(plan)
        write(out / f"reader{i}.json", packet)
    return {"pairs": 6, "controls_per_reader": len(wording_controls.controls())}


def _rank(plan, record):
    _require(set(record) == {"digest", "marks"} and record["digest"] == digest(_render(plan)))
    marks = record["marks"]
    _require(type(marks) is list and len(marks) == len(plan) and all(label in LABELS for label in marks))
    return dict(zip(plan, marks, strict=True))


def evaluate(trial):
    _require(set(trial) == {"seed", "readers"})
    plans = _plan(trial["seed"])
    ratings = [_rank(p, r) for p, r in zip(plans, trial["readers"], strict=True)]
    calibration = [
        sum(reader[name, None] == label for name, (_, _, label) in wording_controls.controls().items())
        for reader in ratings
    ]
    both = {key: label for reader in ratings for key, label in reader.items() if key[1] is not None}
    changes = Counter()
    labels = {}
    for name in wording_claims.CLAIMS:
        before, after = (both[name, i] for i in (0, 1))
        labels[name] = [before, after]
        if (before == "supported") == (after == "supported"):
            changes["kept_supported" if before == "supported" else "kept_unsupported"] += 1
        else:
            changes["gained" if after == "supported" else "lost"] += 1
    return {
        "control_hits": calibration,
        "control_total_each": len(wording_controls.controls()),
        "paired_propositions": len(labels),
        **{k: changes[k] for k in ("gained", "lost", "kept_supported", "kept_unsupported")},
        "labels": labels,
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--batch", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--replay", type=Path)
    args = cli.parse_args(argv)
    try:
        if args.replay:
            _require(wording_claims.verify(args.batch) == 6)
            trials = read_response(args.replay)["trials"]
            _require(type(trials) is list and trials and len({t["seed"] for t in trials}) == len(trials))
            results = [evaluate(trial) for trial in trials]
            write(args.out, {"results": results})
            summary = [{k: v for k, v in row.items() if k != "labels"} for row in results]
        else:
            summary = prepare(args.batch, args.out)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, RecursionError):
        cli.exit(2, "Could not bind or score the local evidence trial.\n")
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
