"""Replay twice against a fixed page and keep arithmetic separate from diagnostic judgments."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

from experiments.log_sample import ledger, revision, revision_score
from triage import holmes_io

_DIGEST = "8def5a2b64da36a563db0efbac46d1130d1f6ad4051d62808f23187538dd948c"
_REPLIES = "3065122f4cf2582096f619d86a6226db979e14e502216e9d82ce6177637deb82"
_PATH = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "log_ledger_answers.json"


def reference(rows):
    """Independent integer accounting of projected HTTP rows and earliest contrary examples."""
    orders, slow, failed = set(), set(), set()
    durations = {}
    for line, kind, status, ms in rows:
        ledger._REQUIRE(line not in durations)
        durations[line] = ms
        if kind == "O":
            orders.add(line)
        if ms >= 180:
            slow.add(line)
        if (kind == "O" and status // 100 != 2) or (kind == "P" and status // 100 in (4, 5)):
            failed.add(line)
    ordered = sorted(durations[k] for k in orders)
    n = len(ordered)
    center = (ordered[(n - 1) // 2] + ordered[n // 2]) / 2 if n else None
    p90 = sorted(durations.values())[len(rows) * 9 // 10] if rows else None
    numbers = [
        len(slow),
        len(orders),
        len(orders & slow),
        len(orders & failed),
        len(slow - failed),
        center,
        p90,
    ]
    ledger._REQUIRE(numbers == ledger.totals(rows))

    def claim(subject, predicate):
        return min(subject - predicate, default="T") if subject else "U"

    return numbers + [claim(slow, orders), claim(orders, slow), claim(slow, failed)]


def check(rows, answer):
    ledger._REQUIRE(type(answer) is list and len(answer) == 10)
    result = []
    for i, (expected, actual) in enumerate(zip(reference(rows), answer, strict=True)):
        if type(expected) is str:
            result.append(type(actual) is str and actual == expected)
        elif i == 5 and expected is not None:
            result.append(type(actual) in (int, float) and actual == expected)
        else:
            result.append(type(actual) is type(expected) and actual == expected)
    return result


def score(books, replies):
    stats = {}
    paired = {}
    changes = Counter()
    for i in range(1, 7):
        group = books[(i - 1) % 3]
        assisted = i in ledger.ASSISTED
        arm = "hint" if assisted else "review"
        first, second = (replies[k][i - 1] for k in ("first", "second"))
        ledger._REQUIRE(set(first) == set(second) == set(group))
        for label, rows in group.items():
            a, b = (check(rows, ans[label]) for ans in (first, second))
            for task, slots in (("numbers", range(7)), ("claims", range(7, 10)), ("pages", (10,))):
                counts = stats.setdefault(arm, {}).setdefault(
                    task, Counter(dict.fromkeys(("fixed", "lost", "wrong", "both"), 0))
                )
                for j in slots:
                    before, after = (all(a), all(b)) if j == 10 else (a[j], b[j])
                    revision_score._transition(counts, before, after)
                    if task != "numbers":
                        continue
                    if not before:
                        changes["initial_" + arm + "_" + str(j + 1)] += 1
                    if before != after:
                        changes[("lost_" if before else "fixed_") + arm + "_" + str(j + 1)] += 1
                    paired.setdefault(((i - 1) % 3, label, j), {})[arm] = (before, after)
    contrasts = Counter(
        dict.fromkeys(("shared_error", "only_hint_fixed", "only_review_fixed", "both_fixed", "both_missed"), 0)
    )
    for pair in paired.values():
        (a, b), (c, d) = pair["review"], pair["hint"]
        if not a and not c:
            contrasts["shared_error"] += 1
            contrasts[
                "both_fixed"
                if b and d
                else "only_review_fixed"
                if b
                else "only_hint_fixed"
                if d
                else "both_missed"
            ] += 1
    for group in stats.values():
        for counts in group.values():
            total = counts["fixed"] + counts["wrong"]
            counts["net"] = counts["fixed"] - counts["lost"]
            counts["repair_fraction"] = [counts["fixed"], total] if total else None
    return {"arms": stats, "paired_numbers": contrasts, "changes": changes}


def replay():
    books = ledger.groups()
    ledger._REQUIRE(ledger.digest(books) == _DIGEST)
    replies = holmes_io.parse_object(_PATH.read_text(encoding="utf8"))
    ledger._REQUIRE(set(replies) == {"first", "second"})
    h = hashlib.sha256()
    for turn in ("first", "second"):
        ledger._REQUIRE(len(replies[turn]) == 6)
        for record in replies[turn]:
            h.update((revision._encode(record) + "\n").encode())
    ledger._REQUIRE(h.hexdigest() == _REPLIES)
    return score(books, replies)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--out", type=Path)
    args = cli.parse_args(argv)
    result = json.dumps(replay(), indent=2, sort_keys=True)
    if args.out:
        revision.write(args.out, result + "\n")
    print(result)


if __name__ == "__main__":
    main()
