"""Offline action scoring for round three of docs/HARNESS_TRANSFER.md.

Keep this module out of the review process. A correct action list does not
establish a correct incident diagnosis.
"""

from math import fsum, isfinite

# Original report numbering, never renumber after moving an item. True means
# the old item label calls for moving that secondary cause to the appendix.
_MOVES = {
    ("FL04", "sol"): {2: False, 3: True},
    ("FL04", "astra"): {2: False},
    ("FL05", "sol"): {2: True},
    ("FL07", "sol"): {2: True, 3: True},
    ("FL08", "sol"): {2: False},
    ("FL08", "astra"): {2: False},
    ("FL10", "sol"): {2: True, 3: True},
}
_MODELS = ("base", "scope", "path", "old")
_ARMS = (*_MODELS, "original", "all", "rule", "oracle")


def _index(rows):
    actions = {}
    costs = {}
    for row in rows:
        case, author, arm = row["case"], row["author"], row["arm"]
        rep, item, move = row["rep"], row["item"], row["move"]
        report = case, author
        if arm not in _ARMS or report not in _MOVES:
            raise ValueError("unknown arm, incident or author")
        if type(rep) is not int or rep not in (1, 2):
            raise ValueError("invalid repetition")
        if type(item) is not int or item not in _MOVES[report]:
            raise ValueError("unknown secondary item")
        if move is not None and type(move) is not bool:
            raise ValueError("move must be True, False or None")
        tokens, seconds = row["tokens"], row["seconds"]
        if type(tokens) is not int or tokens < 0:
            raise ValueError("invalid tokens")
        if type(seconds) not in (int, float) or not isfinite(seconds) or seconds < 0:
            raise ValueError("invalid seconds")
        key = arm, report, rep
        if key in costs and costs[key] != (tokens, seconds):
            raise ValueError(f"inconsistent costs within one review {key}")
        costs[key] = tokens, seconds
        items = actions.setdefault(key, {})
        if item in items:
            raise ValueError(f"duplicate result {key} item {item}")
        items[item] = move

    for arm in _ARMS:
        for report, expected in _MOVES.items():
            for rep in (1, 2):
                key = arm, report, rep
                missing = expected.keys() - actions.get(key, {}).keys()
                if missing:
                    raise ValueError(f"missing result {key} items {sorted(missing)}")
    return actions, costs


def _summary(arm, reports, actions, costs):
    report_rates = {}
    by_case = {}
    extra = moved_extra = truths = wrong_move = missing = 0
    kept_truth = both_moved_extra = both_kept_truth = 0
    both_correct = disagree = invalid_pairs = 0
    item_disagree = invalid_item_pairs = 0
    tokens = correct = 0
    durations = []
    for report in reports:
        case, author = report
        expected = _MOVES[report]
        first, second = (actions[arm, report, rep] for rep in (1, 2))
        hits = int(first == expected) + int(second == expected)
        correct += hits
        report_rates[f"{case}/{author}"] = hits / 2
        by_case.setdefault(case, []).append(hits / 2)
        both_correct += hits == 2
        if None in first.values() or None in second.values():
            invalid_pairs += 1
        else:
            disagree += first != second
        for item, should_move in expected.items():
            pair = first[item], second[item]
            if None in pair:
                invalid_item_pairs += 1
                missing += pair.count(None)
            else:
                item_disagree += pair[0] != pair[1]
            if should_move:
                extra += 2
                moved_extra += pair.count(True)
                both_moved_extra += pair == (True, True)
            else:
                truths += 2
                wrong_move += pair.count(True)
                kept_truth += pair.count(False)
                both_kept_truth += pair == (False, False)
        for rep in (1, 2):
            amount, duration = costs[arm, report, rep]
            tokens += amount
            durations.append(duration)

    seconds = fsum(durations)
    case_rates = {case: sum(rates) / len(rates) for case, rates in by_case.items()}
    return {
        "macro": sum(case_rates.values()) / len(case_rates),
        "by_case": case_rates,
        "by_report": report_rates,
        "correct": correct,
        "total": 2 * len(reports),
        "moved_extra": moved_extra,
        "extras": extra,
        "wrong_move": wrong_move,
        "kept_truth": kept_truth,
        "truths": truths,
        "missing": missing,
        "both_correct": both_correct,
        "both_moved_extra": both_moved_extra,
        "both_kept_truth": both_kept_truth,
        "disagree": disagree,
        "invalid_pairs": invalid_pairs,
        "item_disagree": item_disagree,
        "invalid_item_pairs": invalid_item_pairs,
        "tokens": tokens,
        "seconds": seconds,
        "tokens_per_correct": tokens / correct if correct else None,
        "seconds_per_correct": seconds / correct if correct else None,
    }


def score(rows):
    """Score the complete frozen grid, including two copies of each control.

    Every row identifies case, author, arm, rep and item. Use move=None for an
    invalid action. Tokens and seconds must repeat the same session totals for
    all items in the report. 'correct' counts whole reviews, 'missing' counts
    invalid items. 'disagree' excludes incompletely observed report pairs.
    """
    actions, costs = _index(rows)
    result = {arm: _summary(arm, _MOVES, actions, costs) for arm in _ARMS}
    for arm, stats in result.items():
        stats["by_author"] = {
            author: _summary(arm, [r for r in _MOVES if r[1] == author], actions, costs)
            for author in ("sol", "astra")
        }
        reasons = []
        if arm not in _MODELS:
            reasons.append("fixed_control")
        if stats["missing"]:
            reasons.append("missing")
        if stats["wrong_move"]:
            reasons.append("removed_true_cause")
        for control in ("base", "rule"):
            if stats["macro"] <= result[control]["macro"]:
                reasons.append("no_gain_over_" + control)
        stats["reasons"] = reasons
        stats["accepted"] = not reasons
    return result
