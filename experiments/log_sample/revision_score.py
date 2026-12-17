"""Recompute paired citation scores. Output only counts, never the submitted or source rows."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

from experiments.log_sample import revision as task
from triage import holmes_io

_SHEETS = "004960b3d795c2e738dd3118eca3d4dd3d255257e5e7aca7ca16fda17a366335"
_ANSWERS = "809642ee4f2e2ebbb2b5c1d7f8f556e1d669994995b66d29b68402a88801fc37"
_FIXTURE = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "log_revision_answers.json"
_KINDS = ("failed", "slow_successful_checkout", "fast_checkout", "slow_other", "paired")
_MISSING = object()


def _evidence(rows, visible):
    """Possible citations are one-based original positions, not abstract request counts."""
    complete = {i + 1: rows[i] for i in visible if rows[i][task.EVENT] == "request complete"}
    errors = {i + 1: rows[i][task.ID] for i in visible if rows[i][task.EVENT] == "request error"}
    failed = {i for i, r in complete.items() if 500 <= r[task.STATUS] < 600}
    checkout = {i for i, r in complete.items() if r[task.METHOD] == "POST" and r[task.PATH] == "/cart/checkout"}
    slow = {i for i, r in complete.items() if r[task.MS] >= 180}
    ok = {i for i, r in complete.items() if 200 <= r[task.STATUS] < 300}
    paired = {(i, j) for i in failed for j, alias in errors.items() if alias == complete[i][task.ID]}
    peak = None
    if complete:
        index = min(complete, key=lambda i: (-complete[i][task.MS], i))
        peak = (index, complete[index][task.MS])
    return (failed, slow & checkout & ok, checkout - slow, slow - checkout, paired), peak


def _item(answer, pos, width):
    return answer[pos] if type(answer) is list and len(answer) == width else _MISSING


def _pair(value):
    if type(value) is list and len(value) == 2 and all(type(v) is int for v in value):
        return tuple(value)
    return _MISSING


def _judge(value, evidence, full):
    if not evidence:
        return value == ("N" if full else "U")
    return (value if type(value) is int else _pair(value)) in evidence


def _peak(value, expected):
    return value is None if expected is None else _pair(value) == expected


def _transition(counts, before, after):
    counts["both" if before and after else "lost" if before else "fixed" if after else "wrong"] += 1


def _measure(rows, first, second, reserve):
    pref = _item(first, 6, 7)
    task._require(type(pref) is str and pref in tuple(task.CHOICES))
    initial = set(range(len(rows) - task.FIRST, len(rows)))
    extra = task.pick(rows, pref, reserve)
    seen = initial.union(extra)
    full = len(seen) == len(rows)
    a, p = _evidence(rows, initial)
    b, q = _evidence(rows, seen)
    all_rows, top = _evidence(rows, range(len(rows)))
    other, _ = _evidence(rows, initial.union(task.pick(rows, pref, not reserve)))
    counts = Counter(
        {
            "pages": 1,
            "extra": len(extra),
            "bytes": len(task._display(rows, extra).encode()),
            "whole": int(full),
            "choice_" + pref: 1,
        }
    )
    peaks = Counter(
        {
            "first_global": int(p == top and _peak(_item(first, 5, 7), p)),
            "final_global": int(q == top and _peak(_item(second, 5, 6), q)),
            "changed_visible": int(p != q),
        }
    )
    _transition(peaks, _peak(_item(first, 5, 7), p), _peak(_item(second, 5, 6), q))
    cases = {}
    for j, name in enumerate(_KINDS):
        old, new = _item(first, j, 7), _item(second, j, 6)
        prev = _judge(old, a[j], False)
        now = _judge(new, b[j], full)
        _transition(counts, prev, now)
        counts["first_cited"] += int(prev and bool(a[j]))
        counts["final_cited"] += int(now and bool(b[j]))
        counts["unknown_to_cited"] += int(prev and old == "U" and now and bool(b[j]))
        counts["unknown_to_absent"] += int(prev and old == "U" and now and new == "N")
        counts["still_unknown"] += int(prev and old == "U" and now and new == "U")
        counts["premature_no_first"] += int(old == "N")
        counts["premature_no_final"] += int(new == "N" and not full)
        if all_rows[j] and not a[j]:
            cases[name] = bool(b[j] and now)
            counts["hidden"] += 1
            counts["available"] += int(bool(b[j]))
            counts["found"] += int(cases[name])
            counts["found_" + name] += int(cases[name])
            counts["if_reserve"] += int(bool(b[j] if reserve else other[j]))
            counts["if_original"] += int(bool(other[j] if reserve else b[j]))
    return counts, peaks, cases


def score(pages, answers):
    arms = ("original", "reserve")
    states = ("both", "lost", "fixed", "wrong")
    keys = (*states, *("found_" + kind for kind in _KINDS), *("choice_" + c for c in task.CHOICES))
    counts = {k: Counter(dict.fromkeys(keys, 0)) for k in arms}
    peaks = {k: Counter(dict.fromkeys(states, 0)) for k in arms}
    paired = {k: {} for k in arms}
    prefs = {k: {} for k in arms}
    for n in range(1, 2 * task.BOOKS + 1):
        group = task.book(pages, n)
        first, second = (answers[turn][n - 1] for turn in ("first", "second"))
        for label, (rows, reserve) in group.items():
            arm = arms[int(reserve)]
            stats, peak, cases = _measure(rows, first.get(label), second.get(label), reserve)
            counts[arm].update(stats)
            peaks[arm].update(peak)
            key = (n - 1) % task.BOOKS, label
            prefs[arm][key] = first[label][-1]
            paired[arm].update({(*key, name): found for name, found in cases.items()})
    left, right = paired.values()
    task._require(left.keys() == right.keys())
    pairs = Counter(dict.fromkeys(("both", "only_original", "only_reserve", "neither"), 0))
    for key in left:
        a, b = left[key], right[key]
        pairs["both" if a and b else "only_original" if a else "only_reserve" if b else "neither"] += 1
    pairs["pages_with_hidden"] = len({key[:2] for key in left})
    pairs["pages_with_difference"] = len({key[:2] for key in left if left[key] != right[key]})
    agreed = sum(prefs["original"][k] == prefs["reserve"][k] for k in prefs["original"])
    return {"claims": counts, "peaks": peaks, "paired": pairs, "same_preference": agreed}


def replay():
    pages, _ = task.sample()
    task._require(task.digest(pages) == _SHEETS)
    answers = holmes_io.parse_object(_FIXTURE.read_text(encoding="utf8"))
    task._require(set(answers) == {"first", "second"})
    digest = hashlib.sha256()
    for turn in ("first", "second"):
        task._require(len(answers[turn]) == 2 * task.BOOKS)
        for answer in answers[turn]:
            digest.update((task._encode(answer) + "\n").encode())
    task._require(digest.hexdigest() == _ANSWERS)
    return score(pages, answers)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--out", type=Path)
    args = cli.parse_args(argv)
    result = json.dumps(replay(), sort_keys=True, indent=2)
    if args.out:
        task.write(args.out, result + "\n")
    print(result)


if __name__ == "__main__":
    main()
