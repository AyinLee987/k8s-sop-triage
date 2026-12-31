"""R398. Score first-hop warnings only where a new suggestion changes service."""

from scripts.dependency_guard_score import CATALOG

SIGNALS = ("strict", "absent", "invisible")


def _summary(events, rows):
    conflict = {j for j, r in rows.items() if r["pair"]}
    bad = {j for j in conflict if rows[j]["old_hit"]}
    good = {j for j in conflict if rows[j]["interface_hit"]}

    def cases(ids):
        return sorted({rows[j]["case"] for j in ids})

    policies = {}
    for name in (*SIGNALS, "keep", "interface"):
        veto = {
            j
            for j in conflict
            if name == "keep" or (name in SIGNALS and events[rows[j]["case"]][name])
        }
        blocked, lost = bad & veto, good & veto
        policies[name] = {
            "veto": sorted(veto),
            "blocked": sorted(blocked),
            "blocked_cases": cases(blocked),
            "lost": sorted(lost),
            "lost_cases": cases(lost),
            "net_vs_interface": len(blocked) - len(lost),
            "gain": sorted(good - veto),
            "harm": sorted(bad - veto),
        }
    return {
        "n": len(rows),
        "conflicts": sorted(conflict),
        "conflict_cases": cases(conflict),
        "policies": policies,
    }


def score(events, rows):
    """Group R397 receipts by dataset and original dispatch. Holds are not sends."""
    groups = {k: {"send": {}, "hold": {}} for k in ("q", "u")}
    for j, r in rows.items():
        k = r["case"]
        if not all(type(events[k][f]) is bool for f in SIGNALS):
            raise ValueError("invalid first-hop signal")
        groups[k[0]][r["dispatch"]][j] = r
    for group in groups.values():
        remaining = {j: r for j, r in group["send"].items() if r["pair"] != CATALOG}
        for mode in ("send", "hold"):
            group[mode] = _summary(events, group[mode])
        group["send"]["excluding_catalog"] = _summary(events, remaining)
    return groups
