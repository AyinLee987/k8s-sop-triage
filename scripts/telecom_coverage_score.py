"""R412. Check observability of both endpoints before considering model experiments."""

from collections import defaultdict

LEVELS = ("pod", "service")


def _counts(values):
    if len(values) != 2 or any(type(n) is not int or n < 0 for n in values):
        raise ValueError("expected two non-negative window counts")
    return list(values)


def _traffic(calls, paired, target):
    if not all(t <= p <= c for c, p, t in zip(calls, paired, target, strict=True)):
        raise ValueError("inconsistent R412 paired counts")
    return {
        "calls": calls,
        "paired": paired,
        "rate": [n / d if d else None for n, d in zip(paired, calls, strict=True)],
        "target_pairs": target,
    }


def _ticket(window, label):
    level, component = label["level"], label["component"]
    if level not in LEVELS or type(window["overlap"]) is not bool:
        raise ValueError("invalid R412 window")
    side = LEVELS.index(level)
    metrics = _counts(window["metrics"].get(component, [0, 0]))
    calls = _counts(window["calls"])
    edges = {}
    for docker, db, before, after in window["pairs"]:
        if (docker, db) in edges:
            raise ValueError("duplicate aggregated edge")
        edges[docker, db] = _counts([before, after])
    incident = {e: v for e, v in edges.items() if e[side] == component}
    paired = [sum(v[i] for v in edges.values()) for i in range(2)]
    target = [sum(v[i] for v in incident.values()) for i in range(2)]
    # Five distinct observations do not guarantee a full 600-second history.
    ready = not window["overlap"] and min(metrics) >= 5 and target[0] >= 10
    return {
        "level": level,
        "component": component,
        "overlap": window["overlap"],
        "metric_present": component in window["metrics"],
        "metrics": metrics,
        **_traffic(calls, paired, target),
        "qualified": ready,
    }, [edge for edge, counts in incident.items() if ready and counts[0] >= 10]


def _summary(tickets):
    def total(field):
        return [sum(row[field][i] for row in tickets.values()) for i in range(2)]

    def ids(test):
        return sorted(k for k, row in tickets.items() if test(row))

    def per_window(field, test):
        return [
            sorted(k for k, row in tickets.items() if test(row[field][i]))
            for i in range(2)
        ]

    # These traffic totals describe all windows, including overlapping ones.
    # Tickets marked as overlapping cannot supply qualification or shared edges.
    return {
        "n": len(tickets),
        **_traffic(total("calls"), total("paired"), total("target_pairs")),
        "overlap": ids(lambda r: r["overlap"]),
        "missing": ids(lambda r: not r["metric_present"]),
        "metrics_ok": per_window("metrics", lambda n: n >= 5),
        "no_metrics": per_window("metrics", lambda n: not n),
        "no_target_pairs": per_window("target_pairs", lambda n: not n),
        "pre_supported": ids(lambda r: r["target_pairs"][0] >= 10),
        "qualified": ids(lambda r: r["qualified"]),
    }


def _binding(taxonomy):
    reasons = defaultdict(set)
    for level, counts in taxonomy.items():
        for reason, n in counts.items():
            if type(n) is not int or n < 0:
                raise ValueError("invalid historical count")
            if n:
                reasons[reason].add(level)
    totals = {level: sum(counts.values()) for level, counts in taxonomy.items()}
    shared = sorted(
        reason for reason, levels in reasons.items() if set(LEVELS) <= levels
    )
    return {
        "n": sum(totals.values()),
        "counts": taxonomy,
        "totals": totals,
        "shared_reasons": shared,
        "bound": all(totals.get(level) for level in LEVELS) and not shared,
        "all_level_bound": bool(reasons) and all(len(s) == 1 for s in reasons.values()),
    }


def score(windows, labels, taxonomy):
    """Only qualified tickets can witness a shared, individually supported edge."""
    if windows.keys() != labels.keys():
        raise ValueError("R412 ticket sets differ")
    tickets = {}
    evidence = defaultdict(lambda: {level: [] for level in LEVELS})
    for k in sorted(windows):
        row, edges = _ticket(windows[k], labels[k])
        tickets[k] = row
        for edge in edges:
            evidence[edge][row["level"]].append(k)
    shared = [
        {"docker": docker, "db": db, **sides}
        for (docker, db), sides in sorted(evidence.items())
        if all(sides.values())
    ]
    by_level = {
        level: _summary({k: row for k, row in tickets.items() if row["level"] == level})
        for level in LEVELS
    }
    gate = {level: len(row["qualified"]) >= 2 for level, row in by_level.items()}
    gate["shared"] = bool(shared)
    binding = _binding(taxonomy)
    return {
        "n": len(windows),
        "tickets": tickets,
        "by_level": by_level,
        "shared": shared,
        "taxonomy": binding,
        "one_way_only": binding["bound"],
        "gate": gate,
        "passed": all(gate.values()),
    }
