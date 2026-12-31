"""R375. Score handoff transitions only after sealing the label-free ledger."""

from collections import Counter

from scripts import dispatch_followup as stage

h, need, d = stage.h, stage.need, stage.d
DOC = d.DOC.with_name("DISPATCH_CHANGES.json")
DIGEST = "381ec4e5f48082fa19bd0b247c3cfe964bf8cff0e158fc66bbb81119de399f47"
STRATEGIES = ("none", "all", "mismatch")
UNITS = ("right", "watch", "absent", "wrong", "extra")


def assignment(rows):
    return {r["service"]: r["mechanism"] for r in rows if r["action"] == "dispatch"}


def status(rows, truth):
    active = assignment(rows)
    waiting = {v["service"]: v["mechanism"] for v in rows if v["action"] == "watch"}
    return {
        s: (
            "right"
            if active.get(s) == m
            else "wrong"
            if s in active
            else "watch"
            if s in waiting
            else "absent"
        )
        for s, m in truth.items()
    } | {s: "extra" for s in active if s not in truth}


def evaluate(before, now, change, truth):
    old = assignment(before)
    new = assignment(now)
    lost = []
    fixed = []
    removed_error = []
    switched = []
    for i, r in enumerate(before, 1):
        s = r["service"]
        if s not in old or old[s] == new.get(s):
            continue
        if old[s] == truth.get(s):
            lost.append(i)
        elif s not in new:
            removed_error.append(i)
        elif new[s] == truth.get(s):
            fixed.append(i)
        else:
            switched.append(i)
    need(sorted(lost + removed_error + fixed + switched) == change["expected"])
    alerts = {
        "none": [],
        "all": change["expected"],
        "mismatch": sorted(change["missing"] + change["spurious"]),
    }
    return {
        "lost": lost,
        "fixed": fixed,
        "dropped_wrong": removed_error,
        "still_wrong": switched,
        "alerts": alerts,
        "status": status(now, truth),
        "exact": new == truth,
        "filled": sorted(s for s in truth if s not in old and new.get(s) == truth[s]),
        "new_error": sorted(
            s for s, m in new.items() if truth.get(s) != m and old.get(s) != m
        ),
    }


def detector(rows, policy):
    # A case is a hit only if the alert and the actual loss refer to the
    # same original line in the same review. Campaigns reuse initial records.
    touched = set()
    matched = set()
    losses = set()
    flagged = found = regressions = interrupted = removed = opportunities = 0
    for key, entry in rows.items():
        scene = key[0]
        alerts = set(entry["alerts"][policy])
        actual = set(entry["lost"])
        regressions += len(actual)
        opportunities += bool(alerts)
        flagged += len(alerts)
        found += len(alerts & actual)
        interrupted += len(alerts & set(entry["fixed"]))
        removed += len(alerts & set(entry["dropped_wrong"]))
        if alerts:
            touched.add(scene)
        if actual:
            losses.add(scene)
        if alerts & actual:
            matched.add(scene)
    sites = {k[0] for k in rows}
    expected = len(touched) * len(losses) / len(sites) if sites else 0
    return {
        "lines": flagged,
        "reviews": opportunities,
        "matches": found,
        "missed": regressions - found,
        "corrected": interrupted,
        "dropped_wrong": removed,
        "evaluated": len(sites),
        "flagged_sites": sorted(touched),
        "loss_sites": sorted(losses),
        "matched_sites": sorted(matched),
        "random_expected": expected,
        "advance": len(matched) >= 2
        and 2 * len(matched) > len(losses)
        and 2 * len(matched) >= len(touched)
        and len(matched) > expected
        and interrupted == 0,
    }


def summary(rows, truth):
    count = Counter({key: 0 for key in UNITS})
    cpu = Counter({key: 0 for key in UNITS})
    exact = 0
    for (s, _), items in rows.items():
        keys = truth[s]
        statuses = status(items, keys)
        exact += assignment(items) == keys
        count.update(statuses.values())
        cpu.update(statuses[name] for name, m in keys.items() if m == "cpu")
    return {"n": len(rows), "exact": exact, "status": dict(count), "cpu": dict(cpu)}


def fold_classes(labels):
    """The sealed task offered 'other', never a distinct config option."""
    groups = {}
    for s, services in labels.items():
        groups[s] = {}
        for name, mechanism in services.items():
            if mechanism in ("app", "network", "cpu"):
                groups[s][name] = mechanism
            elif mechanism == "config":
                groups[s][name] = "other"
            else:
                raise ValueError("unsupported mechanism in reference")
    return groups


def score(plan, first, data, labels):
    truth = fold_classes(labels)
    before = stage.originals(plan, first)
    result = {}
    ledger = {"first": before, "A": {}, "B": {}}
    for j, (s, a, i) in first["jobs"].items():
        if data["changes"][j] is None:
            continue
        latest = data["reviews"][j]["marks"]["entries"]
        ledger[a][s, i] = latest
        result[s, a, i] = evaluate(before[s, i], latest, data["changes"][j], truth[s])
    complete = ledger["A"].keys() & ledger["B"].keys()
    paired = {
        a: summary({k: v for k, v in rs.items() if k in complete}, truth)
        for a, rs in ledger.items()
    }
    excluded = {s for s, items in labels.items() if "config" in items.values()}
    missing_option = {
        a: [
            [s, i, name]
            for (s, i), rs in rows.items()
            if (s, i) in complete
            for name, m in assignment(rs).items()
            if m == "other" and labels[s].get(name) == "config"
        ]
        for a, rows in ledger.items()
    }
    strict = {
        a: summary(
            {k: v for k, v in rows.items() if k in complete and k[0] not in excluded},
            labels,
        )
        for a, rows in ledger.items()
    }
    raw = {
        a: summary({k: v for k, v in rows.items() if k in complete}, labels)
        for a, rows in ledger.items()
    }
    original = sum(len(assignment(before[s, i])) for s, _, i in result)
    checks = Counter()
    for e in data["changes"].values():
        if e is not None:
            checks.update(row["kind"] for row in e["changes"])
            checks.update(missing=len(e["missing"]), spurious=len(e["spurious"]))
    records = list(first["first"].values()) + list(data["reviews"].values())
    tokens = [sum(r["usage"][i] for r in records if r["usage"]) for i in range(3)]
    return {
        "all": {a: summary(rs, truth) for a, rs in ledger.items()},
        "paired_broad": paired,
        "paired_without_config": strict,
        "unsupported_exact_keys": sorted(excluded),
        "other_for_config": missing_option,
        "unadjusted_literal_only": raw,
        "opportunities": original,
        "valid": len(result),
        "changes": dict(checks),
        "policy": {k: detector(result, k) for k in STRATEGIES},
        "events": [[s, a, i, r] for (s, a, i), r in sorted(result.items())],
        "issues": dict(Counter(r["issue"] for r in records if r["issue"])),
        "tokens": tokens,
    }


def verified():
    plan = d.verified()
    first = stage.verified()
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data["first"] == stage.DIGEST)
    need(stage.forecast(plan, first, data["reviews"]) == data["changes"])
    truth = d.old.r.s.labels(plan["meta"])
    return score(plan, first, data, truth)


if __name__ == "__main__":
    print(h.encode(verified()))
