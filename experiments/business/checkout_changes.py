"""Can a change of checkout bottleneck be certified with incomplete timing?

Only for a known successful serial path, two independent order windows,
and exact client clocks. A missing call can cost zero or take any share
of its gap. No assumption that an individual component can only slow down.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from dataclasses import dataclass, replace
from itertools import combinations, pairwise, permutations
from pathlib import Path

from triage.redecision import require

from . import checkout_components as lab

_KEYS = (*lab.BASE, lab.OUTSIDE)


@dataclass
class Envelope:
    # One feasible completion leaves every gap outside the missing calls.
    example: dict[str, int]
    # Each layout assigns the observed subsequence to full path positions.
    # Every gap can be split independently among its admissible owners.
    layouts: tuple[tuple[tuple[int, frozenset[str]], ...], ...]

    def upper(self, x, y):
        """Largest x - y across completions. None is the constant zero."""
        if x == y:
            return 0

        def contribution(d, owners):
            # A linear difference reaches its maximum by assigning this gap
            # to x if possible, otherwise any owner other than y if available.
            if x in owners:
                return d
            return -d if len(owners) == 1 and y in owners else 0

        def seen(k):
            return self.example[k] if k in lab.BASE else 0

        return (
            seen(x)
            - seen(y)
            + max(sum(contribution(d, owners) for d, owners in layout) for layout in self.layouts)
        )


def envelope(view, ordered):
    steps = lab.methods(view.lines)
    durations = view.durations()
    point = {k: sum(v) for k, v in durations.items()}
    free = view.paid - sum(point.values())
    point[lab.OUTSIDE] = free
    if not ordered:
        counts = Counter(steps)
        owners = frozenset([lab.OUTSIDE, *(k for k in counts if len(durations[k]) < counts[k])])
        return Envelope(point, (((free, owners),),))

    names = tuple(k for k, _, _ in view.calls)
    ends = [0, *(e for _, _, e in view.calls)]
    starts = [*(s for _, s, _ in view.calls), view.paid]
    gaps = [a - b for a, b in zip(starts, ends, strict=True)]
    layouts = set()
    for positions in combinations(range(len(steps)), len(names)):
        if tuple(steps[i] for i in positions) != names:
            continue
        # Repeated methods can fit several positions. Keep every arrangement.
        slots = pairwise((-1, *positions, len(steps)))
        layout = tuple(
            (d, frozenset((lab.OUTSIDE, *steps[l + 1 : r])))
            for d, (l, r) in zip(gaps, slots, strict=True)
            if d
        )
        layouts.add(layout)
    require(layouts)
    return Envelope(point, tuple(layouts))


def certify(ref, now):
    """All admissible completions must have exactly this positive leader set."""
    example = lab._leaders({k: now.example[k] - ref.example[k] for k in _KEYS})

    # Each order can be completed independently. To bound the change
    # in x minus the change in y, reverse their roles in the reference.
    def above(x, y):
        return now.upper(x, y) + ref.upper(y, x)

    if not example:
        return () if all(above(k, None) <= 0 for k in _KEYS) else None
    leader = example[0]
    if above(None, leader) >= 0:
        return None
    for k in _KEYS:
        if k == leader:
            continue
        if k in example:
            if above(k, leader) > 0 or above(leader, k) > 0:
                return None
        elif above(k, leader) >= 0:
            return None
    return example


def compare(reference, current):
    choices = lab.compare(reference, current)
    return {
        "visible_change": choices["change"],
        "nondecreasing": choices["bounded"],
        "budget": certify(envelope(reference, False), envelope(current, False)),
        "serial": certify(envelope(reference, True), envelope(current, True)),
    }


def variants(row, masks):
    yield "intact", row
    if masks:

        def hide(i, n):
            return replace(row, calls=row.calls[:i] + row.calls[i + n :])

        for i in range(len(row.calls)):
            yield "one", hide(i, 1)
        for i in range(row.lines):
            yield "line", hide(2 * i + 1, 2)


def score(rows, forward):
    lab.summarize(rows, forward)
    subjects = lab.plan()
    metrics = {}
    for index, _ in enumerate(lab.CARTS):
        start = index * len(subjects)
        inputs = [lab.view(row) for row in rows[start : start + len(subjects)]]
        for left, right in permutations(range(len(inputs)), 2):
            for label, observed in variants(inputs[right], forward):
                picked = compare(inputs[left], observed)
                truth = lab._leaders({k: subjects[right].get(k, 0) - subjects[left].get(k, 0) for k in _KEYS})
                result = metrics.setdefault(
                    label, {rule: Counter(exact=0, wrong=0, unknown=0) for rule in picked}
                )
                for rule, pick in picked.items():
                    result[rule]["unknown" if pick is None else "exact" if pick == truth else "wrong"] += 1
                require(picked["budget"] is None or picked["budget"] == picked["serial"])
                require(picked["serial"] is None or picked["serial"] == truth)
    return metrics


def run(source):
    return {
        key: score(lab.context._run(source, f, "TestCheckoutComponents"), f)
        for key, f in (("original", False), ("forwarded", True))
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    print(json.dumps(run(parser.parse_args().source), sort_keys=True))
