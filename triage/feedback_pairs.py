"""Paired binary outcomes for independent runs with the same registered conditions."""

from collections import Counter, defaultdict


def transitions(rows):
    """Compare matching repeat slots and bound the discordance under legal re-pairings.

    One row per slot: (question, condition, left event, right event). Only repeats
    of the same question under the same conditions may be permuted. Within each
    such block the overlap ranges from max(0, a+b-n) to min(a,b) by construction.
    """
    counts, by_question = Counter(), Counter()
    blocks = defaultdict(Counter)
    for sid, condition, left, right in rows:
        if type(left) is not bool or type(right) is not bool:
            raise ValueError("expected boolean outcomes")
        counts[left, right] += 1
        by_question[sid] += right - left
        blocks[sid, condition][left, right] += 1
    if not counts:
        raise ValueError("no pairs")
    a = counts[True, True] + counts[True, False]
    b = counts[True, True] + counts[False, True]
    fewest = sum(max(0, c[True, True] - c[False, False]) for c in blocks.values())
    most = sum(c[True, True] + min(c[True, False], c[False, True]) for c in blocks.values())
    return {
        "left": a,
        "right": b,
        "both": counts[True, True],
        "left_only": counts[True, False],
        "right_only": counts[False, True],
        "neither": counts[False, False],
        "net": b - a,
        "left_only_min": a - most,
        "left_only_max": a - fewest,
        "right_only_min": b - most,
        "right_only_max": b - fewest,
        "questions_up": sum(n > 0 for n in by_question.values()),
        "questions_down": sum(n < 0 for n in by_question.values()),
        "questions_tied": sum(n == 0 for n in by_question.values()),
    }
