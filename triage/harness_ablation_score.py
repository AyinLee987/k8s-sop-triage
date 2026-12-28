"""Offline, paired 2x2 analysis for round four of docs/HARNESS_TRANSFER.md."""

# (Correct action, last legal item). 0 retains the entire draft.
_CASES = {"FL04-r2": (2, 3), "FL10-r3": (2, 2), "FL10-r1": (0, 1)}
_ARMS = (
    "empty_generic",
    "empty_split",
    "lib_generic",
    "lib_split",
    "picked",
    "rerun",
    "base",
    "rule",
    "direct",
)
_FAMILIES = ("FL04", "FL10")


def _blocks(rows):
    grid = {(case, rep): {} for case in _CASES for rep in (1, 2)}
    for row in rows:
        case, rep, arm, move = (row[key] for key in ("case", "rep", "arm", "move"))
        if type(rep) is not int or (case, rep) not in grid or arm not in _ARMS:
            raise ValueError("unknown report, repetition or arm")
        if move is not None and (
            type(move) is not int or not 0 <= move <= _CASES[case][1]
        ):
            raise ValueError("move must be a valid item, 0 or None")
        block = grid[case, rep]
        if arm in block:
            raise ValueError(f"duplicate result {case} {rep} {arm}")
        block[arm] = move

    blocks = []
    for (case, rep), moves in grid.items():
        missing = set(_ARMS) - moves.keys()
        if missing:
            raise ValueError(f"missing rows {case} {rep} {sorted(missing)}")
        target = _CASES[case][0]
        hits = {arm: int(moves[arm] == target) for arm in _ARMS}
        blocks.append(
            {
                "case": case,
                "rep": rep,
                "expected": target,
                "moves": moves,
                "hits": hits,
                "effects": _effects(hits),
            }
        )
    return blocks


def _effects(hits):
    # Each contrast is within one shared reference run, before any averaging.
    lib_generic = hits["lib_generic"] - hits["empty_generic"]
    lib_split = hits["lib_split"] - hits["empty_split"]
    split_empty = hits["empty_split"] - hits["empty_generic"]
    split_lib = hits["lib_split"] - hits["lib_generic"]
    return {
        "library_generic": lib_generic,
        "library_split": lib_split,
        "split_empty": split_empty,
        "split_lib": split_lib,
        "library": (lib_generic + lib_split) / 2,
        "split": (split_empty + split_lib) / 2,
        "interaction": lib_split - lib_generic,
    }


def _mean(records):
    return {name: sum(r[name] for r in records) / len(records) for name in records[0]}


def _aggregate(blocks, field):
    cases = {
        case: _mean([b[field] for b in blocks if b["case"] == case]) for case in _CASES
    }
    families = {
        family: _mean([r for case, r in cases.items() if case.startswith(family + "-")])
        for family in _FAMILIES
    }
    return cases, families, _mean(list(families.values()))


def _compare(blocks, macro, arm, reference):
    counts = dict.fromkeys(("changed", "hurt", "unchanged", "missing"), 0)
    for b in blocks:
        if b["moves"][arm] is None or b["moves"][reference] is None:
            counts["missing"] += 1
        elif b["hits"][arm] == b["hits"][reference]:
            counts["unchanged"] += 1
        elif b["hits"][arm]:
            counts["changed"] += 1
        else:
            counts["hurt"] += 1
    counts["net"] = counts["changed"] - counts["hurt"]
    counts["macro_delta"] = macro[arm] - macro[reference]
    return counts


def summarize(rows):
    """Score all 54 results. Use explicit None for an invalid or absent action.

    A missing action earns zero but is never a decision to keep an item. Only
    fully observed pairs count as corrections or regressions. The original
    direct-injection decision is not reconsidered in this ablation.
    """
    blocks = _blocks(rows)
    cases, families, macro = _aggregate(blocks, "hits")
    report_effects, family_effects, effects = _aggregate(blocks, "effects")
    arms = {}
    for arm in _ARMS:
        correct = sum(b["hits"][arm] for b in blocks)
        missing = sum(b["moves"][arm] is None for b in blocks)
        wrong_move = sum(
            b["moves"][arm] not in (None, 0, b["expected"]) for b in blocks
        )
        stats = {
            "correct": correct,
            "total": len(blocks),
            "raw": correct / len(blocks),
            "macro": macro[arm],
            "missing": missing,
            "wrong_move": wrong_move,
            "by_case": {case: rates[arm] for case, rates in cases.items()},
            "by_family": {family: rates[arm] for family, rates in families.items()},
        }
        reasons = []
        if arm in ("base", "rule", "direct"):
            reasons.append("historical_control")
        if missing:
            reasons.append("missing")
        if wrong_move:
            reasons.append("removed_true_cause")
        for control in ("base", "rule"):
            pair = _compare(blocks, macro, arm, control)
            stats["vs_" + control] = pair
            if pair["missing"] and not missing:
                reasons.append("missing_" + control)
            if pair["hurt"]:
                reasons.append("hurt_vs_" + control)
            if pair["macro_delta"] <= 0:
                reasons.append("no_gain_over_" + control)
        stats["accepted"] = not reasons
        stats["reasons"] = reasons
        arms[arm] = stats
    return {
        "arms": arms,
        "effects": effects,
        "effects_by_family": family_effects,
        "effects_by_case": report_effects,
        "blocks": blocks,
        "composition": {
            "vs_" + ref: _compare(blocks, macro, "lib_split", ref)
            for ref in ("picked", "rerun")
        },
    }
