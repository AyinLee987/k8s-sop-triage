"""Measure sensitivity to representation separately from assignment decisions."""

from scripts import queue_score as old
from scripts import rank_units as units

h, need = units.h, units.need
DOC = units.DOC.with_name("RANK_UNITS_RESULT.json")
DIGEST = "40fe99e0e6f44ce627071da13cdaa74e7f00693097e9c2d8966d09e5451ce682"


def read(board):
    names = [v["name"] for v in board]
    need(len(set(names)) == len(names))
    svc = names[0].split("_")[0].replace("-db", "") if names else None
    return {
        "names": names,
        "leader": names[0] if names else None,
        "service": svc,
        "tie": len(board) > 1 and board[0]["score"] == board[1]["score"],
    }


def summary(cases, origin, trial):
    need(cases.keys() == origin.keys() == trial.keys())
    original = {k: read(v) for k, v in origin.items()}
    current = {k: read(v) for k, v in trial.items()}

    def changed(key):
        return sorted(k for k in origin if original[k][key] != current[k][key])

    def matches(views):
        return {k for k, v in views.items() if v["service"] == cases[k]["service"]}

    def agrees(views):
        return {
            k for k, v in views.items() if v["service"] == cases[k]["first"]["service"]
        }

    before, after = matches(original), matches(current)
    send = {k for k, r in cases.items() if r["first"]["dispatch"] == "send"}
    flips = agrees(current) ^ agrees(original)
    return {
        "n": len(current),
        "hits": len(after),
        "gain": sorted(after - before),
        "loss": sorted(before - after),
        "fixed_services": sorted({cases[k]["service"] for k in after - before}),
        "first_agree": len(agrees(current)),
        "first_changed": sorted(flips),
        "send_changed": sorted(send & flips),
        "send_agree": len(send & agrees(current)),
        "top_metric": changed("leader"),
        "top_service": changed("service"),
        "order": changed("names"),
        "members": sorted(
            k for k in current if set(original[k]["names"]) != set(current[k]["names"])
        ),
        "values": sorted(k for k in current if trial[k] != origin[k]),
        "tied": sorted(k for k, c in current.items() if c["tie"]),
        "empty": sorted(k for k, c in current.items() if c["leader"] is None),
    }


def check(base, sensitivity):
    better = base["std"]
    other = base["drop"]
    checks = {
        "stable": all(
            not p["order"] and not p["top_service"] for p in sensitivity["std"].values()
        ),
        "at_least_two": better["hits"] >= base["raw"]["hits"] + 2,
        "different_services": len(better["fixed_services"]) >= 2,
        "beats_removal": better["hits"] > other["hits"]
        or (
            better["hits"] == other["hits"] and len(better["loss"]) < len(other["loss"])
        ),
    }
    return {"criteria": checks, "advance": all(checks.values())}


def collect():
    r = units.verified()
    cases = old.verified()["score"]["cases"]

    def get(arm, method):
        return {k: units.board(rec, arm, method) for k, rec in r.items()}

    source = get("base", "raw")
    need(all(read(v)["service"] == cases[k]["baro"] for k, v in source.items()))
    base = {m: summary(cases, source, get("base", m)) for m in units.METHODS}
    sensitivity = {
        m: {a: summary(cases, get("base", m), get(a, m)) for a in ("down", "up")}
        for m in units.METHODS
    }
    counts = {}
    for arm in units.FACTORS:
        rows = [rec["scales"][arm] for rec in r.values()]
        counts[arm] = {
            **{
                f: sum(row[f] for row in rows)
                for f in ("eligible", "flat_before", "flat_then_varies")
            },
            **{
                f: sum(len(row[f]) for row in rows)
                for f in ("zero", "small", "invalid", "switched")
            },
        }
    zeros = [
        k
        for k, rec in r.items()
        if rec["unique"][rec["scales"]["base"]["links"]["raw"]][0][0]
        in rec["scales"]["base"]["zero"]
    ]
    return {
        "input": units.DIGEST,
        "archive": old.DIGEST,
        "counts": counts,
        "zero_top": sorted(zeros),
        "base": base,
        "changes": sensitivity,
        "decision": check(base, sensitivity),
    }


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and obj == collect())
    return obj


if __name__ == "__main__":
    obj = verified()
    for method, row in obj["base"].items():
        print(method, row["hits"], len(row["gain"]), len(row["loss"]))
    print(h.encode(obj["decision"]))
