"""Paired net changes with one shared unknown per disputed incident version."""

from collections import Counter, defaultdict
from itertools import product

_ARMS = {"path", "scope", "base", "rule", "original", "all"}
_FIELDS = {"case", "author", "arm", "actor_rep", "judge_rep", "version", "passed"}
_REPS = (1, 2)
_METRICS = ("n", "win", "loss", "tie", "missing", "low", "high")


def _index(rows, treatment, control):
    # A draft is keyed by incident and author. The score is keyed by incident
    # and rendered version, including reuse across authors or action repeats.
    drafts = defaultdict(dict)
    scores = defaultdict(dict)
    arms = {treatment, control}
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or not _FIELDS <= row.keys():
            raise ValueError("incomplete handoff score row")
        case, author, arm = row["case"], row["author"], row["arm"]
        actor, judge = row["actor_rep"], row["judge_rep"]
        version, passed = row["version"], row["passed"]
        if (
            not all(
                isinstance(x, str) and x.strip() for x in (case, author, arm, version)
            )
            or arm not in _ARMS
            or not all(type(n) is int and n in _REPS for n in (actor, judge))
            or (passed is not None and type(passed) is not bool)
        ):
            raise ValueError("invalid handoff score row")
        arms.add(arm)
        key = case, author, arm, actor, judge
        if key in seen:
            raise ValueError("duplicate draft score")
        seen.add(key)
        versions = drafts[case, author]
        if versions.setdefault((arm, actor), version) != version:
            raise ValueError("draft changed between judges")
        if scores[case, version].setdefault(judge, passed) is not passed:
            raise ValueError("contradictory score for the same version")
    # Unique keys and closed domains imply that equality covers every cell.
    if not drafts or len(seen) != len(drafts) * len(arms) * len(_REPS) ** 2:
        raise ValueError("incomplete handoff pairs")
    return drafts, scores


def compare(rows, treatment="path", control="scope") -> list[dict]:
    """Compare each action/judge repeat pair. Bounds are net counts, not rates."""
    if treatment == control or treatment not in _ARMS or control not in _ARMS:
        raise ValueError("expected two distinct handoff arms")
    drafts, scores = _index(rows, treatment, control)
    output = []
    for actor, judge in product(_REPS, repeat=2):
        cases = {}
        weights = Counter()
        for (case, _), versions in sorted(drafts.items()):
            stats = cases.setdefault(case, dict.fromkeys(_METRICS, 0))
            t, c = versions[treatment, actor], versions[control, actor]
            weights[case, t] += 1
            weights[case, c] -= 1
            a, b = scores[case, t][judge], scores[case, c][judge]
            if a is None or b is None:
                outcome = "missing"
            elif a == b:
                outcome = "tie"
            else:
                outcome = "win" if a else "loss"
            stats["n"] += 1
            stats[outcome] += 1

        # Net each version's signed multiplicity before bounding its one score.
        # Missing grades still contribute to these bounds, even when paired
        # with a valid score. Identical drafts cancel without imputation.
        for (case, version), weight in weights.items():
            pair = scores[case, version]
            if pair[1] is None or pair[1] != pair[2]:
                low, high = min(0, weight), max(0, weight)
            else:
                low = high = weight * int(pair[1])
            cases[case]["low"] += low
            cases[case]["high"] += high
        total = {key: sum(s[key] for s in cases.values()) for key in _METRICS}
        output.append(
            {"actor_rep": actor, "judge_rep": judge, **total, "by_case": cases}
        )
    return output
