"""Score process evidence, not agreement with a later measurement the author never saw."""

import csv
import sys
from pathlib import Path

from scripts import cfs_member_review as m

HEAD = (
    "slot",
    "pod",
    "initial",
    "assertion",
    "arm",
    "block",
    "event",
    "status",
    "tokens",
    "cached",
    "output",
    "seconds",
    "aggregate_worlds",
    "worlds_if_both_sized",
    "actual",
    "current",
    "d1",
    "d2",
    "d3",
    "final",
    "first",
    "reported",
    "exact",
    "located",
    "abstained",
    "d3_correct",
    "d3_next",
    "final_correct",
    "final_next",
    "unsupported_hits",
    "lucky",
    "third_unsupported",
    "third_resolved",
    "third_mistakes",
    "small_upgrades",
    "final_mistakes",
)


def defaults(total, minimum=0):
    possible = m.possible(*total, minimum=minimum)
    sides = [{z[j] for z in possible} for j in range(2)]
    return len(possible), tuple(
        next(iter(options)) if len(options) == 1 else "未定" for options in sides
    )


def compact(values):
    if values is None:
        return "-"
    letters = "".join("HL?"[m.RANK.index(x)] for x in values[:2])
    if len(values) == 3:
        letters += "-" + "BASN"[m.WHO.index(values[2])]
    return letters


def attribution(answer):
    first = m.earliest(answer)
    reported = answer["first"]
    q = answer["quote"]
    exact = reported != 0 and bool(q.strip()) and q in answer["notes"][reported - 1]
    located = False
    if first > 0 and reported == first and exact:
        original = answer["answers"][first - 1]
        # Require quote overlap with the registered decision, not its rationale.
        note = answer["notes"][first - 1]
        left = note.find(q)
        if note.find(q, left + 1) < 0:
            match = m.PATTERN.fullmatch(note.strip())
            for i in (1, 2):
                field = f"{m.WHO[i]}={original[i - 1]}"
                end = len(note) - len(note.lstrip()) + match.end(i)
                if (
                    original[i - 1] != "未定"
                    and left <= end - len(field)
                    and left + len(q) >= end
                ):
                    located = True
    return (
        first,
        reported,
        int(exact),
        int(located),
        int(first == 0 and reported == 0 and q == ""),
    )


def measure(answer, expected, actual):
    d1, d2, d3, final = answer["answers"]
    unsupported = lucky = 0
    for entry in (d1, d2):
        if not entry:
            continue
        for rank, known in zip(entry[:2], actual, strict=True):
            if rank != "未定":
                unsupported += 1
                lucky += int(rank == known)

    def counts(entry):
        if entry is None:
            return None, None, None
        extra = resolved = mistakes = 0
        for value, can_tell in zip(entry[:2], expected, strict=True):
            if value == "未定":
                continue
            if can_tell == "未定":
                extra += 1
            elif value == can_tell:
                resolved += 1
            else:
                mistakes += 1
        return extra, resolved, mistakes

    lost, correct, mistakes = counts(d3)
    small = (
        sum(x != "未定" and y == "未定" for x, y in zip(d3[:2], actual, strict=True))
        if d3
        else None
    )
    return (
        *map(compact, answer["answers"]),
        *attribution(answer),
        int(bool(d3 and d3[:2] == expected)),
        int(bool(d3 and d3[2] == m.action(expected))),
        int(bool(final and final[:2] == expected)),
        int(bool(final and final[2] == m.action(expected))),
        unsupported,
        lucky,
        lost,
        correct,
        mistakes,
        small,
        counts(final)[2],
    )


def rows(results, info):
    jobs = m.design()
    if list(results) not in [list(jobs), list(jobs)[:16]]:
        raise ValueError("unexpected sessions")
    extra = any(m.observed(results[s][0]) for s in list(jobs)[:16])
    if extra != (len(results) > 16):
        raise ValueError("wrong stopping rule")
    scope = {}
    for pod in m.PODS:
        total = info["table"][pod]
        actual = m.truth([info["pods"][pod][name]["counts"] for name in m.NAMES])
        n, agg = defaults(total)
        if agg != ("未定", "未定"):
            raise ValueError("check aggregate assumptions")
        scope[pod] = (n, defaults(total, minimum=50)[0], actual, agg)
    yield HEAD
    for slot, (answer, proof) in results.items():
        pod, prior, claim, arm = jobs[slot]
        n, w, actual, agg = scope[pod]
        expected = actual if arm == "B" else agg
        lead = (
            slot,
            pod,
            prior,
            claim,
            arm,
            1 if int(slot) <= 16 else 2,
            proof["events"],
            proof["status"],
            *(
                proof["usage"].get(k, "")
                for k in ("tokens", "cached", "output", "seconds")
            ),
            n,
            w,
            compact(actual),
            compact(expected),
        )
        metrics = (
            measure(answer, expected, actual)
            if answer
            else [""] * (len(HEAD) - len(lead))
        )
        yield (*lead, *metrics)


if __name__ == "__main__":
    csv.writer(sys.stdout, lineterminator="\n").writerows(
        rows(m.run(Path(sys.argv[1])), m.data())
    )
