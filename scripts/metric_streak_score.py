"""R414. Score frozen endpoint suggestions, keeping unlabelled windows separate."""

METHODS = ("share", "count", "absent", "union", "up", "absolute")
PREFIX = {"pod": "docker_", "service": "db_"}


def _rate(n, d):
    return n / d if d else None


def _coverage(pages, ids):
    by_level = {}
    for level, prefix in PREFIX.items():
        rows = [
            (k, r)
            for k in sorted(ids)
            for name, r in pages[k]["rows"].items()
            if name.startswith(prefix)
        ]
        usable = sorted({k for k, r in rows if r["testable"]})
        n = sum(r["testable"] == 0 for _, r in rows)
        by_level[level] = {
            "entities": len(rows),
            "no_testable": n,
            "no_testable_rate": _rate(n, len(rows)),
            "testable_windows": usable,
            "no_testable_windows": sorted(ids - set(usable)),
            "no_testable_window_rate": _rate(len(ids) - len(usable), len(ids)),
            "columns": {
                f: sum(r[f] for _, r in rows) for f in ("eligible", "testable", "hits")
            },
            "suggestions": {
                m: sum((pages[k]["picks"][m] or "").startswith(prefix) for k in ids)
                for m in METHODS
            },
        }
    missing = {
        k for k in ids if not any(r["testable"] for r in pages[k]["rows"].values())
    }
    decisions = {}
    for m in METHODS:
        picked = {k for k in ids if pages[k]["picks"][m] is not None}
        decisions[m] = {
            "n": len(picked),
            "rate": _rate(len(picked), len(ids)),
            "suggested": sorted(picked),
            "abstain": sorted(ids - picked),
        }
    stable = {
        k: pages[k]["rows"].get(pages[k]["picks"]["share"], {}).get("stable")
        for k in sorted(ids)
    }
    return {
        "n": len(ids),
        "no_testable": sorted(missing),
        "by_level": by_level,
        "methods": decisions,
        "winner_stable": stable,
    }


def score(pages, labels, flow, short):
    """Missing suggestions miss; an unlabelled suggestion is not a false positive."""
    keys = set(labels)
    if not set(short) <= keys <= pages.keys() or flow.keys() != keys:
        raise ValueError("unmatched streak windows")
    for p in pages.values():
        if p["picks"].keys() != set(METHODS):
            raise ValueError("incomplete frozen choices")
        for entity, r in p["rows"].items():
            if (
                not entity.startswith(tuple(PREFIX.values()))
                or not 0 <= r["hits"] <= r["testable"] <= r["eligible"]
            ):
                raise ValueError("invalid entity coverage")
    if any(
        v["level"] not in PREFIX or not v["component"].startswith(PREFIX[v["level"]])
        for v in labels.values()
    ):
        raise ValueError("invalid component level")

    def evaluate(ids):
        methods = {}
        baseline = {k for k in ids if flow[k] == labels[k]["component"]}
        for m in ("flow", *METHODS):
            picks = {k: flow[k] if m == "flow" else pages[k]["picks"][m] for k in ids}
            valid = {k for k in ids if picks[k] is not None}
            hits = {k for k in valid if picks[k] == labels[k]["component"]}
            methods[m] = {
                "hit": len(hits),
                "correct": sorted(hits),
                "wrong": sorted(valid - hits),
                "abstain": sorted(ids - valid),
                "gain": sorted(hits - baseline),
                "loss": sorted(baseline - hits),
                "by_level": {
                    l: sum(labels[k]["level"] == l for k in hits) for l in PREFIX
                },
            }
        return {"n": len(ids), "ids": sorted(ids), "methods": methods}

    full = evaluate(keys)
    leave = evaluate(keys - {"d06"})
    rest = leave["methods"]
    main = full["methods"]
    unlabelled = _coverage(pages, pages.keys() - keys)
    share = main["share"]
    gate = {
        "hits": len(keys) == 6 and share["hit"] >= 4,
        "both_levels": all(share["by_level"].values()),
        "beats_flow": share["hit"] > main["flow"]["hit"],
        "without_d06": "d06" in keys and rest["share"]["hit"] > rest["flow"]["hit"],
        "offsets": all(share["hit"] >= main[m]["hit"] for m in ("up", "absolute")),
        "coverage": unlabelled["n"] > 0 and not unlabelled["no_testable"],
        "budget": 2 * unlabelled["methods"]["share"]["n"] <= unlabelled["n"],
    }
    targets = {}
    for k in sorted(keys):
        r = pages[k]["rows"].get(labels[k]["component"])
        targets[k] = (
            None
            if r is None
            else {field: r[field] for field in ("eligible", "testable", "hits")}
        )
    return {
        "all": full,
        "short": evaluate(set(short)),
        "without_d06": leave,
        "coverage": _coverage(pages, keys),
        "targets": targets,
        "unlabelled": unlabelled,
        "gate": gate,
        "passed": all(gate.values()),
    }
