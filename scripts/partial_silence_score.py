"""R415. Score frozen closure prompts, never treating unlabelled times as negatives."""

from collections import Counter

MINUTES = {"early3": 3, "early5": 5, "main": 10, "late": 11}
MODES = ("main", "early3", "early5")
METHODS = (*MINUTES, "absent", "share", "fixed", "mapped")
STATES = ("suggest", "whole", "gap", "tie", "other", "none")


def _mode(pages, ids, mode):
    records = {k: pages[k]["modes"][mode] for k in sorted(ids)}
    flags = Counter(v["state"] for v in records.values())
    silent = Counter(entity for v in records.values() for entity in v["silent"])
    return {
        "states": {s: flags[s] for s in STATES},
        "testable": sum(v["testable"] for v in records.values()),
        "silent_windows": [k for k, v in records.items() if v["silent"]],
        "silent_entities": dict(sorted(silent.items())),
    }


def _controls(pages, ids):
    rates = {}
    for m in METHODS:
        if m == "late":
            continue
        # Apply the main observability screen to the fixed and comparison rules.
        view = m if m in MODES else "main"
        usable = {k for k in ids if pages[k]["modes"][view]["testable"]}
        hit = {k for k in ids if pages[k]["picks"][m] is not None}
        visible = hit & usable
        rates[m] = {
            "suggested": len(hit),
            "rate": len(hit) / len(ids) if ids else None,
            "testable": len(usable),
            "on_testable": len(visible),
            "testable_rate": len(visible) / len(usable) if usable else None,
        }
    return {
        "n": len(ids),
        "methods": rates,
        "modes": {m: _mode(pages, ids, m) for m in MODES},
    }


def score(pages, labels):
    """The late window is measured from the original event, at minute eleven."""
    if not labels.keys() <= pages.keys():
        raise ValueError("missing R415 event")
    for k, p in pages.items():
        v = p["picks"]
        if v.keys() != set(METHODS) or (k not in labels and v["late"] is not None):
            raise ValueError("invalid silence methods")
        if v["fixed"] != "db_003" or v["mapped"] != ("db_003" if v["main"] else None):
            raise ValueError("invalid fixed-entity control")
        for m in MODES:
            r = p["modes"][m]
            if (
                r["state"] not in STATES
                or type(r["testable"]) is not bool
                or (r["state"] == "suggest") != (v[m] is not None)
            ):
                raise ValueError("inconsistent silence observation")

    close = {k for k, l in labels.items() if l["reason"] == "db close"}
    other = labels.keys() - close
    nodes = {k for k in other if labels[k]["level"] == "node"}
    methods = {}
    for m in METHODS:
        suggested = {k for k in labels if pages[k]["picks"][m] is not None}
        correct = {k for k in close if pages[k]["picks"][m] == labels[k]["component"]}
        methods[m] = {
            "hit": len(correct),
            "correct": sorted(correct),
            "wrong_db": sorted((close & suggested) - correct),
            "miss": sorted(close - suggested),
            "other": sorted(other & suggested),
            "node": sorted(nodes & suggested),
        }

    def breakdown(field):
        groups = {}
        for value in sorted({labels[k][field] for k in other}):
            group = {k for k in other if labels[k][field] == value}
            groups[value] = {
                "n": len(group),
                "suggested": {
                    name: len(group.intersection(summary["other"]))
                    for name, summary in methods.items()
                },
            }
        return groups

    def earliest(k, correct=False):
        return next(
            (
                n
                for m, n in MINUTES.items()
                if pages[k]["picks"][m] is not None
                and (not correct or pages[k]["picks"][m] == labels[k]["component"])
            ),
            None,
        )

    first = {k: earliest(k) for k in sorted(labels)}
    unlabelled = pages.keys() - labels.keys()
    pooled = _controls(pages, unlabelled)
    days = {}
    for day in sorted({p["day"] for p in pages.values()}):
        ids = {k for k, p in pages.items() if p["day"] == day}
        days[day] = {
            "close": sorted(ids & close),
            "other": sorted(ids & other),
            "suggested": sorted(
                k for k in ids & labels.keys() if pages[k]["picks"]["main"]
            ),
            "unlabelled": _controls(pages, ids & unlabelled),
        }
    main = methods["main"]
    rate = pooled["methods"]["main"]
    gate = {
        "coverage": len(close) == 4 and len(other) == 41,
        "hits": main["hit"] >= 3,
        "no_wrong_db": not main["wrong_db"],
        "no_other": not main["other"],
        "testable": rate["testable"] > 0,
        "budget": rate["on_testable"] * 20 <= rate["testable"],
    }
    return {
        "close": sorted(close),
        "other": sorted(other),
        "node": sorted(nodes),
        "other_by_level": breakdown("level"),
        "other_by_reason": breakdown("reason"),
        "databases": sorted({labels[k]["component"] for k in close}),
        "methods": methods,
        "first_minute": first,
        "first_correct_minute": {k: earliest(k, True) for k in sorted(close)},
        "modes": {m: _mode(pages, labels, m) for m in MODES},
        "silent_target": {
            m: sorted(
                k
                for k, l in labels.items()
                if l["component"] in pages[k]["modes"][m]["silent"]
            )
            for m in MODES
        },
        "vs_mapped": {
            "gain": sorted(set(main["correct"]) - set(methods["mapped"]["correct"])),
            "loss": sorted(set(methods["mapped"]["correct"]) - set(main["correct"])),
        },
        "unlabelled": pooled,
        "days": days,
        "gate": gate,
        "passed": all(gate.values()),
    }
