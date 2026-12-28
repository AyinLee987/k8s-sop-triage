"""Offline action score for docs/HARNESS_TRANSFER.md. Never import in an actor."""

from math import isfinite

# Expected item to move (0 means retain everything), number of items in the draft.
_CASES = {"FL10-r3": (2, 2), "FL04-r2": (2, 3), "FL10-r1": (0, 1)}
_ARMS = ("original", "rule", "base", "candidate")
_FAMILIES = ("FL04", "FL10")
_SLOTS = tuple((case, rep) for case in _CASES for rep in (1, 2))


def _index(rows):
    indexed = {}
    for row in rows:
        case, arm, rep = row["case"], row["arm"], row["rep"]
        if arm == "plain":
            arm = "base"
        if (
            case not in _CASES
            or arm not in _ARMS
            or type(rep) is not int
            or rep not in (1, 2)
        ):
            raise ValueError("unknown transfer case, arm or repetition")
        key = case, rep, arm
        if key in indexed:
            raise ValueError(f"duplicate transfer result {key}")
        move, tokens, seconds = row["move"], row["tokens"], row.get("seconds")
        if move is not None and (
            type(move) is not int or not 0 <= move <= _CASES[case][1]
        ):
            raise ValueError("move must be a valid item, 0 or None")
        if arm == "original" and move not in (0, None):
            raise ValueError("original must keep the draft")
        if type(tokens) is not int or tokens < 0:
            raise ValueError("invalid token count")
        if seconds is not None and (
            type(seconds) not in (float, int) or not isfinite(seconds) or seconds < 0
        ):
            raise ValueError("invalid duration")
        indexed[key] = row
    return indexed


def _outcome(move, target):
    if move is None:
        return "missing"
    if move == target:
        return "correct"
    return "wrong_move" if move else "missed_extra"


def _contrast(reference, candidate):
    if "missing" in (reference, candidate):
        return "missing"
    if (reference == "correct") == (candidate == "correct"):
        return "unchanged"
    return "changed" if candidate == "correct" else "hurt"


def _summary(details, arm, indexed):
    outcomes = [d["outcomes"][arm] for d in details]
    correct = outcomes.count("correct")
    missing = outcomes.count("missing")
    by_case = {
        case: sum(d["outcomes"][arm] == "correct" for d in details if d["case"] == case)
        / 2
        for case in _CASES
    }
    by_family = {}
    for family in _FAMILIES:
        rates = [
            rate for case, rate in by_case.items() if case.startswith(family + "-")
        ]
        by_family[family] = sum(rates) / len(rates)
    result = {
        "total": len(outcomes),
        "correct": correct,
        "missing": missing,
        "wrong": len(outcomes) - correct - missing,
        "wrong_move": outcomes.count("wrong_move"),
        "both_correct": sum(rate == 1 for rate in by_case.values()),
        "by_case": by_case,
        "by_family": by_family,
        "macro": sum(by_family.values()) / len(by_family),
    }
    # Charge failures too. Absent measurements are not free executions.
    for unit in ("tokens", "seconds"):
        costs = [indexed.get((case, rep, arm), {}).get(unit) for case, rep in _SLOTS]
        total = None if None in costs else sum(costs)
        result[unit] = total
        result[unit + "_per_correct"] = (
            total / correct if total is not None and correct else None
        )
    return result


def _pairs(details, reference):
    counts = dict.fromkeys(("changed", "hurt", "unchanged", "missing"), 0)
    for d in details:
        counts[d["contrasts"][reference]] += 1
    counts["net"] = counts["changed"] - counts["hurt"]
    return counts


def score(rows):
    """Compare candidate with each control, paired by case and repetition.

    Each dict supplies case, arm, rep, move, tokens and optionally seconds.
    Missing results earn no points and block acceptance. The paired counts
    compare correctness, not wording or a switch between two wrong actions.
    Acceptance only qualifies the change for a further independent check.
    """
    indexed = _index(rows)
    details = []
    for case, rep in _SLOTS:
        target = _CASES[case][0]
        moves = {arm: indexed.get((case, rep, arm), {}).get("move") for arm in _ARMS}
        outcomes = {arm: _outcome(move, target) for arm, move in moves.items()}
        contrasts = {
            arm: _contrast(outcomes[arm], outcomes["candidate"]) for arm in _ARMS[:-1]
        }
        details.append(
            {
                "case": case,
                "rep": rep,
                "expected": target,
                "moves": moves,
                "outcomes": outcomes,
                "contrasts": contrasts,
            }
        )

    arms = {arm: _summary(details, arm, indexed) for arm in _ARMS}
    candidate = arms["candidate"]
    pairs = {}
    for arm in _ARMS[:-1]:
        pairs[arm] = _pairs(details, arm)
        pairs[arm]["macro_delta"] = candidate["macro"] - arms[arm]["macro"]
        pairs[arm]["by_family"] = {
            family: _pairs(
                [d for d in details if d["case"].startswith(family + "-")], arm
            )
            for family in _FAMILIES
        }

    reasons = []
    if any(stats["missing"] for stats in arms.values()):
        reasons.append("missing")
    if candidate["wrong_move"]:
        reasons.append("removed_true_cause")
    if candidate["wrong"]:
        reasons.append("incorrect_candidate")
    for arm in ("base", "rule"):
        if pairs[arm]["macro_delta"] <= 0:
            reasons.append("no_gain_over_" + arm)
    return {
        "arms": arms,
        "pairs": pairs,
        "details": details,
        "accepted": not reasons,
        "reasons": reasons,
    }
