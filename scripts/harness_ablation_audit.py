"""Audit retrieval and execution without opening new sessions or publishing library entries."""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path
from unittest.mock import patch

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import harness_ablation as study
from scripts import harness_probe, harness_transfer
from scripts.harness_audit import audit_run, verify_session
from scripts.harness_probe import cost
from scripts.harness_session import digest, encode, get

STEPS = ("edit0", "edit1", "try0", "try1", "compose", "final")
COMPARATORS = ("select", "rerun")


def verify(parent, blocks):
    """Reconstruct all inputs and compare independent MCP records to raw CLI events."""
    audit_run(parent)
    root = parent / "ablation"
    expected = 26 * blocks
    if (
        not (root / "order.json").exists()
        or not (root / f"block{blocks}.json").exists()
    ):
        raise ValueError("blocks not sealed")
    fail = RuntimeError("audit cannot write inputs or generate output")
    with (
        patch.object(study, "call", side_effect=verify_session) as editors,
        patch.object(harness_probe, "call", side_effect=verify_session) as sol,
        patch.object(study, "put", side_effect=fail),
        patch.object(harness_transfer, "put", side_effect=fail),
    ):
        records = study.run_study(parent, blocks)
    if sol.call_count != expected // 2 or editors.call_count != expected // 2:
        raise ValueError("missing session")
    for i, record in enumerate(records):
        expected_steps = set(STEPS)
        if record["job"]["arm"] == "lib_split":
            expected_steps.update(COMPARATORS)
        folder = root / f"a{i:02}"
        if {f.parent.name for f in folder.glob("*/session.json")} != expected_steps:
            raise ValueError("unexpected execution inventory")
        for name in ("edit0", "edit1", "compose", "select"):
            if name not in expected_steps:
                continue
            input_text = get(folder / name / "input.json")["prompt"]
            if any(
                label in input_text
                for label in ("lib_split", "empty_split", "FL09-r2", "grades_final")
            ):
                raise ValueError("unexpected labels")
            if name in ("compose", "select") and any(
                text in input_text for text in study.ROLES.values()
            ):
                raise ValueError("editor role in comparison prompt")
        for name in ("try0", "try1", "final", "rerun"):
            if name not in expected_steps:
                continue
            if (folder / name / "library.json").exists():
                raise ValueError("improver library leaked to executor")
    return records


def compact_rows(records, first):
    def action(case, rep, arm, move):
        return {"case": case, "rep": rep, "arm": arm, "move": move}

    out = []
    for r in records:
        job = r["job"]
        case, rep = job["case"], job["rep"]
        out.append(action(case, rep, job["arm"], r["final"]["move"]))
        if job["arm"] == "lib_split":
            for a in ("picked", "rerun"):
                out.append(action(case, rep, a, r[a]["move"]))
    for row in first["details"]:
        for key, label in (("base", "base"), ("rule", "rule"), ("candidate", "direct")):
            out.append(action(row["case"], row["rep"], label, row["moves"][key]))
    return out


def access_stats(records):
    counts = {name: Counter() for name in ("enabled", "empty", "selector")}
    choices = {name: Counter() for name in study.VARIANTS}
    for r in records:
        arm = r["job"]["arm"]
        choices[arm][r["choice"]] += 1
        parts = [(o["access"], o["invalid"]) for o in r["offers"]]
        parts.append((r["compose_access"], r["invalid"]))
        if "pick_access" in r:
            parts.append((r["pick_access"], False))
        for i, (a, rejected) in enumerate(parts):
            group = "selector" if i == 3 else ("enabled" if a["available"] else "empty")
            stat = counts[group]
            stat["n"] += 1
            stat["requested"] += int(a["request"])
            stat["read"] += int(a["read"])
            stat["inconsistent"] += int(a["inconsistent"])
            stat["blocked_patch"] += int(rejected)
            if a["read"]:
                stat["declared_" + a["claim"]] += 1
    return {
        "access": {g: dict(c) for g, c in counts.items()},
        "composition_choices": {g: dict(c) for g, c in choices.items()},
    }


def ledger(parent, records):
    usage = {key: Counter() for key in (*study.VARIANTS, *COMPARATORS, "reference")}
    for i, r in enumerate(records):
        folder = parent / "ablation" / f"a{i:02}"
        arm = r["job"]["arm"]
        for step in (*STEPS, *COMPARATORS):
            extra = step in COMPARATORS
            if extra and arm != "lib_split":
                continue
            row = usage[step if extra else arm]
            row.update(cost(get(folder / step / "session.json")))
            row["n"] += 1
    for c in study.CASES:
        for rep in (1, 2):
            ref = get(parent / "check" / f"{c}_base{rep}" / "session.json")
            usage["reference"].update(cost(ref))
            usage["reference"]["n"] += 1
    total = Counter()
    for name, used in usage.items():
        if name != "reference":
            total.update(used)
    usage["new_total"] = total
    return {
        k: {name: round(v, 2) for name, v in vals.items()} for k, vals in usage.items()
    }


def seal(parent, blocks):
    if blocks not in (1, 3):
        raise ValueError("only seal partial blocks")
    records = verify(parent, blocks)
    harness_transfer.locked(
        parent / "ablation" / f"audited{blocks}.json", study.checkpoint(parent, blocks)
    )
    return len(records)


def report(parent):
    from triage.harness_ablation_score import summarize

    records = verify(parent, 6)
    scores = summarize(compact_rows(records, get(parent / "score.json")))
    lesson = get(parent / "frozen.json")["patch"]
    matches = {
        a: sum(
            o["patch"] == lesson
            for r in records
            if r["job"]["arm"] == a
            for o in r["offers"]
        )
        for a in study.VARIANTS
    }
    final = {
        a: sum(r["patch"] == lesson for r in records if r["job"]["arm"] == a)
        for a in study.VARIANTS
    }
    return {
        **scores,
        **access_stats(records),
        "usage": ledger(parent, records),
        "exact_edit": matches,
        "exact_final": final,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("parent", type=Path)
    parser.add_argument("--blocks", choices=(1, 3, 6), type=int, required=True)
    options = parser.parse_args()
    root = options.parent.resolve()
    if options.blocks == 6:
        results = report(root)
        print(digest(results))
        print(encode(results))
    else:
        print(seal(root, options.blocks), "arms checked; outcomes withheld")
