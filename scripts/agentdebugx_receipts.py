"""Can a terminal receipt identify a better step than the earliest code attempt?

Use only the pinned Who&When archive as data. Never run trajectory commands.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
from fractions import Fraction
from itertools import pairwise
from math import comb
from pathlib import Path
from typing import NamedTuple

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import agentdebugx_baseline as base
from scripts import agentdebugx_steps as study

_TERMINAL = "Computer_terminal"
_RESULT = re.compile(
    r"exitcode: (0|[1-9][0-9]*) \(execution (succeeded|failed)\)\nCode output:(.*)", re.DOTALL
)
_CODE = re.compile(r"^```[A-Za-z0-9_+.#-]*[ \t]*\n(.*?)^```[ \t]*$", re.MULTILINE | re.DOTALL)


_INDENTED = re.compile(r"^ {0,3}```[A-Za-z0-9_+.#-]*[ \t]*\n(.*?)^ {0,3}```[ \t]*$", re.MULTILINE | re.DOTALL)
# Sensitivity only. This can join two inline spans across lines.
_BROAD = re.compile(r"(```[^\n]*\n.*?```)", re.DOTALL)


class Pair(NamedTuple):
    step: int
    agent: str
    status: str


def receipts(events, pattern=_CODE):
    found = []
    for i, (send, response) in enumerate(pairwise(events)):
        if response["agent_name"] != _TERMINAL or not send["agent_name"] or send["agent_name"] == _TERMINAL:
            continue
        text = send["output"]
        result = response["output"]
        if type(text) is not str or type(result) is not str:
            continue
        if not any(code.strip() for code in pattern.findall(text.replace("\r\n", "\n"))):
            continue
        m = _RESULT.fullmatch(result.replace("\r\n", "\n"))
        if not m or (m[1] == "0") != (m[2] == "succeeded"):
            continue
        found.append(
            Pair(i, send["agent_name"], "failed" if m[1] != "0" else "output" if m[3].strip() else "empty")
        )
    return found


def choices(seq):
    def first(kinds):
        return next((p.step for p in seq if p.status in kinds), None)

    warning = first({"failed", "empty"})
    return {
        "zero": 0,
        "any": seq[0].step if seq else None,
        "failed": first({"failed"}),
        "empty": first({"empty"}),
        "sender": warning,
        # Post hoc diagnostic. Keep the original first pair when no warning fires.
        "fallback": warning if warning is not None else (seq[0].step if seq else None),
        "response": None if warning is None else warning + 1,
    }


def permuted(seq):
    """Exact mass for first marked attempt after a within-trace shuffle."""
    n = len(seq)
    k = sum(p.status != "output" for p in seq)
    if k == 0:
        return {}
    return {seq[i].step: Fraction(comb(n - 1 - i, k - 1), comb(n, k)) for i in range(n - k + 1)}


def later_output(seq):
    warning = next((p for p in seq if p.status != "output"), None)
    return bool(
        warning
        and any(p.step > warning.step and p.agent == warning.agent and p.status == "output" for p in seq)
    )


def tally(pairs):
    hits = sum(a == b for a, b in pairs)
    misses = sum(a is not None and a != b for a, b in pairs)
    return {"hit": hits, "wrong": misses, "abstain": len(pairs) - hits - misses}


def summarize(trials):
    eligible = [r for r in trials if r["sender"] is not None]
    mixed = [r for r in eligible if len(r["shuffle"]) > 1]

    def report(group):
        return {
            "n": len(group),
            "exact": {k: tally([(r[k], r["gold"]) for r in group]) for k in (*choices([]), "heuristic")},
            "expected_hits": str(sum((r["shuffle"].get(r["gold"], 0) for r in group), Fraction())),
            "changed_from_any": sum(r["sender"] is not None and r["sender"] != r["any"] for r in group),
            "gained": sum(r["any"] != r["gold"] == r["sender"] for r in group),
            "lost": sum(r["any"] == r["gold"] != r["sender"] and r["sender"] is not None for r in group),
            "lost_to_abstention": sum(r["any"] == r["gold"] and r["sender"] is None for r in group),
        }

    return {
        "all": report(trials),
        "same_support": report(eligible),
        "can_shuffle": report(mixed),
        "later_output": report([r for r in eligible if r["later"]]),
        "overlap": sum(r["overlap"] for r in trials),
        "without_overlap": report([r for r in trials if not r["overlap"]]),
    }


def trial(data):
    pilot = set(study.select(data))
    tasks = {}
    for k in sorted(data):
        if k.startswith("Who&When/Algorithm-Generated/") and k not in pilot:
            obj = json.loads(data[k])
            # No projected answer or mistake fields for either rule.
            tasks[k] = base.adapter(
                {"question": obj["question"], "history": obj["history"], "ground_truth": None},
                f"case-{len(tasks)}",
            )
            tasks[k].pop("metadata")
    study.check(len(tasks) == 114)
    heuristic = base.predict(tasks)
    panels = {}
    for mode, pattern in (("strict", _CODE), ("indented", _INDENTED), ("broad", _BROAD)):
        rows = {}
        for k, task in tasks.items():
            seq = receipts(task["events"], pattern)
            guess = heuristic[k]
            rows[k] = {
                **choices(seq),
                "pairs": len(seq),
                "heuristic": None if guess is None else guess[1],
                "shuffle": permuted(seq),
                "later": later_output(seq),
            }
        panels[mode] = rows
    ids = {json.loads(data[k])["question_ID"] for k in pilot}
    report = {}
    for mode, rows in panels.items():
        for k, r in rows.items():
            src = json.loads(data[k])
            r.update(gold=int(src["mistake_step"]), overlap=src["question_ID"] in ids)
            study.check(0 <= r["gold"] < len(tasks[k]["events"]))
        report[mode] = {"pairs": sum(r["pairs"] for r in rows.values()), **summarize(list(rows.values()))}
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("data", type=Path)
    parser.add_argument("--deps", type=Path, required=True)
    args = parser.parse_args()
    if not sys.flags.isolated:
        parser.error("use python -I -B -S")
    sys.addaudithook(base.offline)
    sys.path.append(str(args.deps.resolve(strict=True)))
    code = base.pinned(args.source, True)
    data = base.pinned(args.data, False)
    with tempfile.TemporaryDirectory() as tmp:
        for name, body in code.items():
            dst = Path(tmp) / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(body)
        sys.path.insert(0, tmp)
        print(json.dumps(trial(data), indent=2))


if __name__ == "__main__":
    main()
