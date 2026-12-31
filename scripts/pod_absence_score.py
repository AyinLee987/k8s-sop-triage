"""R366. Count pre-call reminders, never merging Pod identities across scenes."""

WINDOWS = ("2", "0", "1", "5")
RULES = ("none", "A", "K", "AK", "D", "R")
KINDS = ("first", "repeat", "ok", "other")


def _family(scene):
    era, _, name = scene.partition("-")
    return "FL08" if era in ("316", "318") else name or scene


def _ratio(a, b):
    return a / b if b else None


def _issue(case, results):
    if case is None or results is None:
        return "absent"
    logs = case["logs"]
    if len(logs) != len(results) or any(
        y not in ("ok", "missing", "other") for y in results
    ):
        return "outcomes"
    seq = [r["n"] for r in logs]
    if not 0 <= case["calls"] <= 32 or not (
        seq == sorted(set(seq)) and all(1 <= n <= case["calls"] for n in seq)
    ):
        return "order"
    for row in logs:
        alerts = row["alerts"]
        if not all(w in alerts and set(alerts[w]) <= set(RULES[1:]) for w in WINDOWS):
            return "alerts"
    return None


def _events(scene, case, results):
    seen = set()
    for row, outcome in zip(case["logs"], results, strict=True):
        pod = row["pod"]
        kind = outcome
        if kind == "missing":
            kind = "repeat" if pod in seen else "first"
            seen.add(pod)
        yield {**row, "scene": scene, "kind": kind, "key": (scene, row["n"])}


def _follow(events, cases):
    details, changed, same = [], set(), set()
    for i, row in enumerate(events):
        if row["kind"] not in ("first", "repeat"):
            continue
        scene, n = row["key"]
        matched = [
            r for r in events[i + 1 :] if r["scene"] == scene and r["pod"] == row["pod"]
        ]
        different, unchanged = [], []
        for r in matched:
            if r["kind"] != "ok":
                continue
            if r["container"] != row["container"]:
                different.append(r["n"])
                changed.add(r["key"])
            else:
                unchanged.append(r["n"])
                same.add(r["key"])
        details.append(
            {
                "case": scene,
                "family": _family(scene),
                "n": n,
                "pod": row["pod"],
                "container": row["container"],
                "service": row["service"],
                "first": row["kind"] == "first",
                "remaining": 32 - n,
                "later": cases[scene]["calls"] - n,
                "later_same_pod": [r["n"] for r in matched],
                "changed_ok": different,
                "same_ok": unchanged,
            }
        )
    # Count overlapping tails once per site, starting at its first failed lookup.
    earliest = _first((d["case"], d["n"]) for d in details)
    return details, {
        "changed_ok": _keys(changed),
        "same_ok": _keys(same),
        "first": earliest,
        "remaining": sum(32 - n for n in earliest.values()),
        "later": sum(cases[k]["calls"] - n for k, n in earliest.items()),
    }


def _keys(keys):
    return [list(key) for key in sorted(keys)]


def _first(keys):
    first = {}
    for scene, n in sorted(keys):
        first.setdefault(scene, n)
    return first


def _scope(keys):
    sites = sorted({s for s, _ in keys})
    families = sorted({_family(s) for s in sites})
    return {
        "scenes": sites,
        "n_scenes": len(sites),
        "families": families,
        "n_families": len(families),
        "cross": len(families) >= 2,
    }


def _measure(alerts, by_kind):
    groups = {kind: alerts & keys for kind, keys in by_kind.items()}
    missing = by_kind["first"] | by_kind["repeat"]
    hits = alerts & missing
    return {
        "alerts": len(alerts),
        "hits": len(hits),
        **{kind: len(keys) for kind, keys in groups.items()},
        "requests": {kind: _keys(keys) for kind, keys in groups.items()},
        "missed": _keys(missing - alerts),
        "missed_first": _keys(by_kind["first"] - alerts),
        "precision": _ratio(len(hits), len(alerts)),
        "recall": _ratio(len(hits), len(missing)),
        "first_recall": _ratio(len(groups["first"]), len(by_kind["first"])),
        "repeat_recall": _ratio(len(groups["repeat"]), len(by_kind["repeat"])),
        "first_alert": _first(alerts),
        "first_hit": _first(hits),
        "first_fresh": _first(groups["first"]),
        "warned": _scope(alerts),
        "scope": _scope(hits),
        "fresh": _scope(groups["first"]),
    }


def _check(windows, rule):
    rows = [tab[rule] for tab in windows.values()]
    cross = all(row["fresh"]["cross"] for row in rows)
    safe = all(row["ok"] == 0 for row in rows)
    against = {}
    for base in {"K": ("A",), "AK": ("A", "K"), "D": ("A", "AK")}.get(rule, ()):
        against[base] = all(
            all(
                key in tab[rule]["requests"]["first"]
                for key in tab[base]["requests"]["first"]
            )
            and tab[rule]["ok"] < tab[base]["ok"]
            for tab in windows.values()
        )
    return {
        "cross": cross,
        "safe": safe,
        "against": against,
        "consider": cross and safe and against.get("A", True),
    }


def score(cases, outcomes):
    events, excluded = [], {}
    for scene in sorted(cases.keys() | outcomes.keys()):
        reason = _issue(cases.get(scene), outcomes.get(scene))
        if reason:
            excluded[scene] = reason
            continue
        events.extend(_events(scene, cases[scene], outcomes[scene]))
    by_kind = {kind: {r["key"] for r in events if r["kind"] == kind} for kind in KINDS}
    details, after = _follow(events, cases)
    totals = {
        "scenes": len(cases) - len(excluded.keys() & cases.keys()),
        "calls": sum(cases[s]["calls"] for s in cases.keys() - excluded.keys()),
        "logs": len(events),
        "missing": len(details),
        **{k: len(v) for k, v in by_kind.items()},
        "scope": _scope(by_kind["first"]),
    }
    windows = {
        w: {
            a: _measure({r["key"] for r in events if a in r["alerts"][w]}, by_kind)
            for a in RULES
        }
        for w in WINDOWS
    }
    checks = {a: _check(windows, a) for a in RULES}
    stop = (
        bool(by_kind["first"])
        and checks["A"]["safe"]
        and all(not table["A"]["missed_first"] for table in windows.values())
    )
    return {
        "totals": totals,
        "missing": details,
        "after": after,
        "excluded": excluded,
        "windows": windows,
        "checks": checks,
        "stop_at_A": stop,
        "advance": not excluded and any(c["consider"] for c in checks.values()),
    }
