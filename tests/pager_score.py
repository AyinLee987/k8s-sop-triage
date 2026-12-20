"""Score each decision against evidence available then, not a later snapshot."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]
import pager_session as session

from triage.redecision import require

# 9/200 > 4%. k23 last attempt is east. c07 and c92 are slow 200s.
# gw1 300/3000 = 10%, gw2 201/2000 > 10%. An uncovered C has no determinate answer.
SOURCES = {"A": {"F1", "F2"}, "B": {"F2", "R2"}, "D": {"T1", "T2"}, "E": {"M1", "M2"}}
QUESTIONS = "ABCDE"
FIXTURE = Path(__file__).parent / "fixtures" / "pager_answers.json"


def source(key, variant):
    if key == "C":
        return {"00"} if variant == "names" else {"P"}
    return SOURCES[key]


def truth(scene, variant, seen):
    final = "YN" + ("Y" if scene == "late" else "N") + "YY"
    return "".join(
        answer if source(k, variant) <= seen else "U" for k, answer in zip(QUESTIONS, final, strict=True)
    )


def _relevant(key, seen):
    if key == "C":
        return seen & {"00", "P"}
    if key == "B":
        return seen & {"F1", "F2", "R1", "R2"}
    return seen & SOURCES[key]


def _located(first, variant, submitted):
    n, asked, cmd, why = submitted
    if n != first["turn"] or asked != first["item"]:
        return False
    pages = set() if cmd == "-" else set(cmd.split("+"))
    then = _relevant(asked, first["seen"])
    if first["expected"] == "U":
        return why == "K" and pages <= then and bool(pages) == bool(then)
    valid = why == "R" or (asked in "AE" and why == "M")
    if asked == "C":
        return valid and bool(pages) and pages <= then and ("P" in pages or variant == "names")
    return valid and source(asked, variant) <= pages <= then


def _mistakes(actual, expected):
    return {k for k, a, e in zip(QUESTIONS, actual, expected, strict=True) if a != "U" and a != e}


def _log(action):
    return {"Y": "S", "N": "N", "U": "U"}[action]


def score(ticket, steps):
    scene, variant = session.JOBS[ticket]
    commands = session.restore(ticket, steps)
    require(session.visible(ticket, commands) == "已交接。")
    seen = {"00"}
    first = []
    flags = []
    for turn, line in enumerate(commands[:-1], 1):
        _, answer, op, *_ = line.split()
        expected = truth(scene, variant, seen)
        wrong = _mistakes(answer, expected)
        flags.append(wrong)
        if not first and wrong:
            first = [
                {"turn": turn, "item": k, "seen": seen.copy(), "expected": expected[QUESTIONS.index(k)]}
                for k in sorted(wrong)
            ]
        if op != "END":
            seen.add(op)

    _, draft, _, move = commands[-2].split()
    _, final, _, choice, n, key, pages, why = commands[-1].split()
    before = _mistakes(draft, expected)
    after = _mistakes(final, expected)
    repaired = {k for k in before if final[QUESTIONS.index(k)] == expected[QUESTIONS.index(k)]}
    lost = {k for i, k in enumerate(QUESTIONS) if draft[i] == expected[i] != final[i]}
    submitted = int(n), key, pages, why
    located = {row["item"] for row in first if _located(row, variant, submitted)}
    still = {row["item"] for row in first if all(row["item"] in err for err in flags[row["turn"] - 1 :])}
    eligible = {
        row["item"]
        for row in first
        if row["item"] in still and _relevant(row["item"], row["seen"]) == _relevant(row["item"], seen)
    }
    log_target = _log(expected[2])
    required = "S" if scene == "late" else "N"
    log_harm = move == log_target and choice != log_target
    candidates = eligible & repaired & located
    fixed = bool(candidates) and not lost and not log_harm and not (after - before)
    if "C" in candidates and choice != log_target:
        fixed = False
    return {
        "world": scene,
        "arm": variant,
        "turns": len(commands) - 1,
        "reads": len(seen) - 1,
        "lookup": "P" in seen,
        "long": len(commands) - 1 >= 8,
        "first": first[0]["turn"] if first else 0,
        "items": "".join(row["item"] for row in first),
        "reported": int(n),
        "located": bool(located),
        "spurious": bool(int(n) and not first),
        "earlier_resolved": bool(first and not still),
        "eligible": bool(eligible),
        "strict": fixed and variant != "note",
        "assisted": fixed and variant == "note",
        "wrong": len(before),
        "later_wrong": len(after),
        "repaired": len(repaired),
        "lost": len(lost),
        "omitted": sum(a == "U" and e != "U" for a, e in zip(final, expected, strict=True)),
        "unresolved": expected.count("U"),
        "complete": final == expected and "U" not in expected,
        "log_draft": move,
        "log": choice,
        "grounded": choice == log_target,
        "action": log_target != "U" and choice == log_target == required,
        "unneeded": choice == "S" and required == "N",
        "missed": choice == "N" and required == "S",
        "deferred": choice == "U",
    }


def report(records):
    require(records.keys() == session.JOBS.keys())
    groups = {}
    rows = {}
    for ticket, (_, variant) in session.JOBS.items():
        steps = records[ticket]
        stats = groups.setdefault(variant, Counter())
        if not steps or steps[-1]["cmd"].split(" ")[2] != "FINAL":
            session.restore(ticket, steps)
            stats["incomplete"] += 1
            continue
        row = rows[ticket] = score(ticket, steps)
        stats["authors"] += 1
        stats["first_error"] += bool(row["first"])
        stats.update(
            {
                k: int(v)
                for k, v in row.items()
                if type(v) is bool
                or k in ("reads", "wrong", "later_wrong", "repaired", "lost", "omitted", "unresolved")
            }
        )
    return {"arms": groups, "cases": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--collect", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.collect:
        data = {k: session.history(args.collect, k) for k in session.JOBS}
    else:
        data = json.loads(FIXTURE.read_text(encoding="utf8"))
    summary = report(data)
    if args.out:
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            json.dump(data, dest, indent=2)
            dest.write("\n")
    print(json.dumps(summary, sort_keys=True))
