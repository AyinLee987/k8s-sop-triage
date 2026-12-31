"""R437. Charge sequential lookups separately from oracle-access ranking controls."""

from scripts import cart_review_plan as t

h, need, MS = t.h, t.need, t.MS
DOC = t.DOC.with_name("CART_REVIEW_COST.json")
DIGEST = "81e365737417d4fdc703a40f0aed845ded0656893eb19e685fbdd3da27039a0f"
METHODS = ("U", "P", "H", "free", "rank_U", "rank_prev")


def previous(waits, unavailable, free=False):
    trace = []
    last = None
    for read, forced in zip(waits, unavailable, strict=True):
        opened = forced or last is None or last > 11 * MS
        trace.append(opened)
        last = read if free or opened else None
    return trace


def ranked(values, forced, n):
    order = sorted(
        range(len(values)),
        key=lambda i: (not forced[i], values[i] is not None, -(values[i] or 0), i),
    )
    need(sum(forced) <= n <= len(order))
    picked = set(order[:n])
    return [i in picked for i in range(len(order))]


def evaluate(waits, plan, ms):
    missing = [v["fields"] is None for v in plan]
    choices = {k: [v["open"][str(ms)][k] for v in plan] for k in "UP"}
    n = sum(choices["P"])
    choices["H"] = previous(waits, missing)
    choices["free"] = previous(waits, missing, True)
    choices["rank_U"] = ranked([x["bounds"]["U"] for x in plan], missing, n)
    choices["rank_prev"] = ranked([None] + waits[:-1], missing, n)
    rows = {}
    for k, seen in choices.items():
        probes = [i for i, b in enumerate(seen, 1) if b]
        missed = [
            i
            for i, v in enumerate(waits, 1)
            if i not in probes and v is not None and v >= ms * MS
        ]
        uncertain = [i for i, v in enumerate(waits, 1) if i not in probes and v is None]
        rows[k] = {"opened": probes, "missed": missed, "uncertain": uncertain}
    return rows


def compare(plan, actual):
    waits = []
    violations = []
    for choice, obs in zip(plan, actual, strict=True):
        need((choice["window"], choice["seq"]) == (obs["window"], obs["seq"]))
        if obs["invalid"]:
            waits.append(None)
            continue
        value = obs["read"][1] - obs["read"][0]
        waits.append(value)
        for m, bound in choice["bounds"].items():
            if bound is not None and value > bound:
                violations.append([obs["seq"], m])
    windows = {}
    for ms in t.source.LEVELS:
        result = evaluate(waits, plan, ms)
        windows[str(ms)] = {
            **result,
            "saved": len(result["U"]["opened"]) - len(result["P"]["opened"]),
        }
    return {
        "window": plan[0]["window"],
        "violations": violations,
        "unknown": waits.count(None),
        "levels": windows,
    }


def summarize(windows, ms):
    results = [w["levels"][str(ms)] for w in windows]
    out = {
        m: {
            field: sum(len(r[m][field]) for r in results)
            for field in ("opened", "missed", "uncertain")
        }
        for m in METHODS
    }
    saved = [r["saved"] for r in results]
    return {
        **out,
        "saved": saved,
        "extra_skips": sum(saved),
        "positive_windows": sum(x > 0 for x in saved),
    }


def collect():
    plan = t.verified()["rows"]
    actual = t.source.verified()["rows"]
    need(len(plan) == len(actual) == 192)
    windows = [compare(plan[i : i + 24], actual[i : i + 24]) for i in range(0, 192, 24)]
    totals = {str(ms): summarize(windows, ms) for ms in t.source.LEVELS}
    primary = totals["25"]
    retain = (
        not (
            primary["P"]["missed"]
            or primary["P"]["uncertain"]
            or any(w["violations"] for w in windows)
        )
        and primary["positive_windows"] >= 2
    )
    return {
        "frozen": t.DIGEST,
        "actual": t.source.DIGEST,
        "windows": windows,
        "totals": totals,
        "retain": retain,
    }


def verified():
    doc = h.get(DOC)
    need(h.digest(doc) == DIGEST == h.digest(collect()))
    return doc


if __name__ == "__main__":
    print(h.encode(verified()["totals"]))
