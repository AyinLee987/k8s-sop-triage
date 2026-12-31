"""R363. Route paired checks of the second-service reminder and full grid."""

from collections import Counter


def _arm(arm, choices, truth):
    counts = Counter(
        dict.fromkeys(("valid", "invalid", "empty", "exact", "hit", "miss", "extra"), 0)
    )
    exact, each = [], {}
    for case, causes in sorted(truth.items()):
        pair = each[case] = {}
        targets = set(causes)
        for rep in "12":
            picks = choices.get(case, {}).get(arm + rep)
            if (
                not isinstance(picks, list)
                or not all(isinstance(s, str) and s for s in picks)
                or len(picks) != len(set(picks))
            ):
                counts["invalid"] += 1
                pair[rep] = None
                continue
            selected = set(picks)
            row = pair[rep] = {
                "hit": sorted(targets & selected),
                "miss": sorted(targets - selected),
                "extra": sorted(selected - targets),
            }
            counts["valid"] += 1
            counts["empty"] += not selected
            counts["exact"] += selected == targets
            counts.update({field: len(names) for field, names in row.items()})
        if all(
            row is not None and not row["miss"] and not row["extra"]
            for row in pair.values()
        ):
            exact.append(case)
    return {"counts": dict(counts), "exact": exact, "each": each}


def _changes(before, after):
    out = {"added": [], "lost": [], "extra": [], "removed": [], "invalid": []}
    for case, pair in before.items():
        for rep, base in pair.items():
            current = after[case][rep]
            if base is None or current is None:
                out["invalid"].append([case, int(rep)])
                continue
            for field, plus, minus in (
                ("hit", "added", "lost"),
                ("extra", "extra", "removed"),
            ):
                a, b = set(base[field]), set(current[field])
                out[plus].extend([case, int(rep), s] for s in sorted(b - a))
                out[minus].extend([case, int(rep), s] for s in sorted(a - b))
    out["counts"] = {field: len(items) for field, items in out.items()}
    return out


def evaluate(stage, choices, truth):
    """Only a complete confirmation batch can advance to new cases."""
    if stage not in ("hint", "grid", "confirm_hint", "confirm_grid"):
        raise ValueError("unknown stage")
    confirm = stage.startswith("confirm_")
    left, right = "WQ" if stage.endswith("hint") else "QR"
    arms = {a: _arm(a, choices, truth) for a in (left, right)}
    before, after = arms[left]["each"], arms[right]["each"]
    changes = _changes(before, after)
    layout = (
        len(truth) == 9 and all(len(t) == 1 for t in truth.values())
        if confirm
        else len(truth) == 2
        and all(
            len(t) == 2 and set(t.values()) == {"cpu", "network"}
            for t in truth.values()
        )
    )
    valid = layout and choices.keys() == truth.keys() and not changes["invalid"]
    checks = {"layout": layout}
    following = None
    advance = False
    if confirm:
        checks.update(no_loss=not changes["lost"], no_new_extra=not changes["extra"])
        advance = valid and all(checks.values())
    else:
        complete = checks["all_exact"] = len(arms[right]["exact"]) == len(truth)
        if stage == "hint":
            reproduced = checks["network_only"] = all(
                row is not None
                and not row["extra"]
                and len(row["hit"]) == 1
                and truth[case][row["hit"][0]] == "network"
                for case, pair in before.items()
                for row in pair.values()
            )
            if valid and reproduced:
                following = "confirm_hint" if complete else "grid"
        else:
            missed = checks["cpu_missed_each"] = all(
                any(
                    row is not None
                    and any(truth[case][s] == "cpu" for s in row["miss"])
                    for row in pair.values()
                )
                for case, pair in before.items()
            )
            if valid and missed and complete:
                following = "confirm_grid"
    return {
        "stage": stage,
        "next": following,
        "advance": advance,
        "valid": valid,
        "checks": checks,
        "arms": arms,
        "changes": changes,
    }
