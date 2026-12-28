"""Reconcile CLI usage for the Harness transfer study. Never convert token counts to credits."""

import argparse
import csv
import json
import os
import sys
from collections import Counter
from pathlib import Path

from scripts.harness_session import EDITOR, EXECUTOR, get

# Each model invocation appears once. Pure replays do not add charges to the ledger.
PHASES = {
    "train": ("01-03", 12),
    "fixed": ("01-03", 26),
    "check": ("01-03", 12),
    "secondary": ("01-03", 56),
    "ablation": ("04", 156),
    "logswap": ("05", 36),
    "p0_steps": ("06", 28),
    "p0_wait": ("07", 27),
    "p0_keep": ("08", 110),
    "p0_rpc": ("09", 319),
    "validation": ("10", 48),
    "p0_swap": ("11", 225),
    "handoff": ("12", 66),
    "slices": ("13", 124),
    "routes": ("14", 90),
    "qualifier": ("15", 32),
    "statements": ("18", 32),
    "forms": ("23", 12),
    "list_review": ("24", 16),
    "cross-probes-final": ("27", 27),
    "report-network": ("28", 24),
    "network-field": ("29", 72),
}
LATER = {
    "restart32": ("32", 80),
    "handoff36": ("36", 114),
    "catalog40": ("40", 48),
}
COUNTERS = ("input_tokens", "cached_input_tokens", "output_tokens")
FIELDS = ("phase", "model", "calls", "invalid", *COUNTERS)


def ledger(folder):
    request = get(folder / "input.json")
    model = request["model"]
    if model not in (EDITOR, EXECUTOR):
        raise ValueError("unknown model")
    usage = []
    tools = []
    with (folder / "events.jsonl").open("rb") as stream:
        for raw in stream:
            event = json.loads(raw)
            if event["type"] == "turn.completed":
                usage.append(event["usage"])
            if (
                event["type"] == "item.completed"
                and event["item"]["type"] == "tool_call"
            ):
                tools.append(event["item"]["tool"])
    if len(usage) != 1:
        raise ValueError("not exactly one completed turn")
    receipt = usage[0]
    if any(type(receipt.get(k)) is not int or receipt[k] < 0 for k in COUNTERS):
        raise ValueError("invalid usage")
    if receipt["cached_input_tokens"] > receipt["input_tokens"]:
        raise ValueError("cached tokens exceed input")
    accepted = folder / "session.json"
    if accepted.is_file():
        old = get(accepted)
        if (
            old["usage"] != receipt
            or old["model"] != model
            or old["effort"] != "high"
            or old["input_hash"] != request["input_hash"]
        ):
            raise ValueError("saved usage disagrees with CLI")
        invalid = 0
    else:
        if not tools or not (folder / "completed.json").is_file():
            raise ValueError("missing decision without a recorded tool violation")
        invalid = 1
    return model, Counter(calls=1, invalid=invalid, **{k: receipt[k] for k in COUNTERS})


def aggregate(root, expected=PHASES):
    buckets = {}
    for name, (phase, number) in expected.items():
        found = 0
        for path, _, files in os.walk(root / name):
            if {
                "input.json",
                "events.jsonl",
                "session.json",
                "completed.json",
            }.isdisjoint(files):
                continue
            model, counts = ledger(Path(path))
            buckets.setdefault((phase, model), Counter()).update(counts)
            found += 1
        if found != number:
            raise ValueError(f"incomplete phase {name}: {found} of {number}")
    return [
        {"phase": p, "model": m, **{k: c[k] for k in FIELDS[2:]}}
        for (p, m), c in sorted(buckets.items())
    ]


def totals(rows):
    out = {}
    for row in rows:
        if row["model"] not in (EDITOR, EXECUTOR):
            raise ValueError("unexpected expense row")
        for group in ("all", row["model"]):
            out.setdefault(group, Counter()).update(
                {k: int(row[k]) for k in FIELDS[2:]}
            )
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, nargs="?")
    parser.add_argument("--csv", action="store_true")
    parser.add_argument(
        "--through",
        choices=("29", "40"),
        default="29",
        help="last round to include in the study ledger (default 29)",
    )
    args = parser.parse_args()
    recent = args.through == "40"
    if args.root:
        rows = aggregate(args.root, PHASES | LATER if recent else PHASES)
    else:
        public = Path(__file__).resolve().parents[1] / "docs"
        names = ["HARNESS_USAGE.csv"]
        if recent:
            names.append("HARNESS_USAGE_30_40.csv")
        rows = []
        for name in names:
            with (public / name).open(encoding="utf8", newline="") as stream:
                rows.extend(csv.DictReader(stream))
    if args.csv:
        writer = csv.DictWriter(sys.stdout, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    else:
        print(json.dumps(totals(rows)))


if __name__ == "__main__":
    main()
