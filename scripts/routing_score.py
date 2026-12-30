"""R320. Distinguish a suspect handoff from the location of its earliest explicit claim."""

from __future__ import annotations

from collections import Counter
from math import isfinite

from scripts import routing_sessions as s

h, need = s.h, s.need
DOC = s.LOCK.with_name("ROUTING.json")
DIGEST = "ace326afdda3bf18c210bcdb2ee4ef60d7e6020908654217740de1fbc095703d"
METHODS = ("service", "term", "both", "stance")
PICKS = ("first_run", "second_run", "agreement")


def paired(values):
    if None in values:
        return "missing"
    if values[0] != values[1]:
        return "split"
    return values[0]


def direction(record):
    """The alarm has no access to the intervention or the outcome."""
    sig = record["signal"]
    if not sig:
        return None
    return "app" if sig == "network" else "network"


def trigger(record):
    return record["side"] is not None and direction(record) == record["side"]


def read(rows, meta, group):
    jobs = s.schedule(meta, group)
    need(rows.keys() == jobs.keys() and len(rows) == 36)
    result = {}
    for j, (key, repetition) in jobs.items():
        rec = rows[j]
        offsets = meta[key]["offsets"]
        value = rec["marks"]
        need((value is None) == bool(rec["issue"]))
        need(isfinite(rec["elapsed"]) and rec["elapsed"] >= 0)
        cost = rec["usage"]
        if cost is not None:
            need(
                len(cost) == 3
                and all(type(v) is int and v >= 0 for v in cost)
                and cost[2] <= cost[0]
            )
        if value is not None:
            need(set(value) == set(s.SIDES) and cost is not None)
        point = {}
        for side in s.SIDES:
            mark = value[side] if value else None
            point[side] = None
            if mark is None:
                continue
            n = mark["segment"]
            need(type(n) is int and 0 <= n <= len(offsets))
            if n:
                need(type(mark["start"]) is int and type(mark["length"]) is int)
                need(
                    0
                    <= mark["start"]
                    < mark["start"] + mark["length"]
                    <= offsets[n - 1][2]
                )
                need(len(mark["digest"]) == 64)
            else:
                need(mark == {"segment": 0})
            point[side] = n
        result.setdefault(key, [None, None])[repetition - 1] = point
    return result


def order(ref):
    x, y = [ref[k] for k in s.SIDES]
    if "missing" in [x, y]:
        return "missing"
    if "split" in [x, y]:
        return "split"
    if not x and not y:
        return "neither"
    if x == y:
        return "same_segment"
    if not x or not y:
        return "network" if x else "app"
    return "network_then_app" if x < y else "app_then_network"


def at(data, n):
    if type(n) is int and n > 0:
        return data["offsets"][n - 1][:2]
    return None


def examine(data, ref_pair, loc_pair):
    record = data["source"]
    side = direction(record)
    refs = {k: paired([x[k] for x in ref_pair]) for k in s.SIDES}
    loc = {k: [x[k] for x in loc_pair] for k in s.SIDES}
    agreed = {k: paired(v) for k, v in loc.items()}
    suspect = trigger(record)
    outcome = {
        "signal": record["signal"],
        "reference": refs,
        "order": order(refs),
        "locator": loc,
        "agreed": agreed,
        "alert": suspect,
        "opposite": side,
    }
    if side:
        expected = refs[side]
        found = agreed[side]
        outcome["text_alert"] = found > 0 if type(found) is int else found
        outcome["reference_conflict"] = (
            expected > 0 if type(expected) is int else expected
        )
        outcome["target_location"] = at(data, expected)
        if suspect:
            choices = {
                **data["cheap"][side],
                "first_run": loc[side][0],
                "second_run": loc[side][1],
                "agreement": found,
            }
            outcome["pointers"] = {
                name: compare(data, expected, n) for name, n in choices.items()
            }
    return outcome


def compare(data, expected, n):
    addr = at(data, n)
    goal = at(data, expected)
    return {
        "segment": n,
        "location": addr,
        "hit": bool(addr and n == expected),
        "line_hit": bool(addr and addr == goal),
        "window_hit": bool(addr and goal and abs(n - expected) <= 1),
        "read": int(addr is not None),
        "window_read": 1 + int(n > 1) + int(n < len(data["offsets"])) if addr else 0,
    }


def totals(items):
    out = {}
    for k in (*METHODS, *PICKS):
        vals = [x["pointers"][k] for x in items]
        out[k] = {
            f: sum(x[f] for x in vals)
            for f in ("hit", "line_hit", "window_hit", "read", "window_read")
        }
    return out


def costs(rows, selected):
    kept = [v for j, v in rows.items() if j in selected]
    used = [v["usage"] for v in kept if v["usage"] is not None]
    return {
        "jobs": len(kept),
        "with_usage": len(used),
        "issues": sum(bool(v["issue"]) for v in kept),
        "tokens": [sum(v[i] for v in used) for i in range(3)],
        "elapsed_sum": round(sum(v["elapsed"] for v in kept), 3),
    }


def decision(outcomes, scores, targets):
    cheap = max(scores[k]["hit"] for k in METHODS)
    full = scores["agreement"]["hit"]
    hit = {k for k, v in outcomes.items() if v["alert"]}
    accurate = {
        k
        for k, v in outcomes.items()
        if v["alert"] and v["pointers"]["agreement"]["hit"]
    }
    need(hit.issubset(outcomes))
    return {
        "triggered": sorted(hit),
        "missed": sorted(targets - hit),
        "false_alerts": sorted(hit - targets),
        "best_simple": cheap,
        "stable_hits": full,
        "consider_validation": hit == targets == accurate
        and full > cheap
        and len(targets) == 5,
    }


def score(lock, results):
    meta = lock["records"]
    need(set(results) == set(s.GROUPS))
    ref, loc = (read(results[g], meta, g) for g in s.GROUPS)
    need(ref.keys() == loc.keys())
    outcomes = {k: examine(meta[k], ref[k], loc[k]) for k in sorted(ref)}
    usable = {k for k in ref if meta[k]["source"]["signal"] is not None}
    targets = {
        k for k in usable if meta[k]["source"]["side"] != meta[k]["source"]["truth"]
    }
    alerts = {k for k, v in outcomes.items() if v["alert"]}
    scored = totals([outcomes[k] for k in sorted(alerts)])
    old = [r for k, r in meta.items() if k.startswith("316-")]
    need(
        len(usable) == 15
        and len(outcomes) == 18
        and len(old) == 34
        and len(targets) == 5
    )
    coverage = {
        k: sum(
            bool(obj["cheap"][obj["source"]["side"]][k])
            for obj in old
            if obj["source"]["side"]
        )
        for k in METHODS
    }
    spend = {g: costs(v, v) for g, v in results.items()}
    jobs = s.schedule(meta, "locator")
    spend["triggered_only"] = costs(
        results["locator"], {j for j, (k, _) in jobs.items() if k in alerts}
    )
    spend["triggered_once"] = costs(
        results["locator"], {j for j, (k, i) in jobs.items() if k in alerts and i == 1}
    )
    return {
        "reports": outcomes,
        "totals": scored,
        "orders": dict(sorted(Counter(v["order"] for v in outcomes.values()).items())),
        "old": {
            "eligible": sum(bool(v["source"]["signal"]) for v in old),
            "listed": sum(bool(v["source"]["side"]) for v in old),
            "coverage": coverage,
        },
        "cost": spend,
        "decision": decision(outcomes, scored, targets),
    }


def recover(root):
    data = s.execute(root)
    return {"input": s.INPUT, "data": data, "results": score(s.load_inputs(), data)}


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and d["input"] == s.INPUT)
    need(score(s.load_inputs(), d["data"]) == d["results"])
    return d["results"]


if __name__ == "__main__":
    print(verified()["decision"])
