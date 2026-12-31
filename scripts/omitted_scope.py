"""R433. Separate within-incident ranking from deciding when to open a review."""

from fractions import Fraction

from scripts import omitted_cpu_result as previous

t, h, need = previous.t, previous.h, previous.need
DOC = previous.DOC.with_name("OMITTED_SCOPE.json")
DIGEST = "1a0140d6fe248cb338d522ca727a60745f47c2bf4cb291ccaba3722adad46ef7"
ARMS = ("all", "no_sync", "server", "comparable", "trigger", "M")


def pools(rows):
    full = sorted(n for n, v in rows.items() if v["omitted"] and v["T"])
    eligible = [n for n in full if rows[n]["D"] is not None]
    server = [n for n in full if rows[n]["cap"] is not None]
    need(set(eligible) <= set(server))
    return {
        "all": full,
        "no_sync": [n for n in full if n != "promo-feed-sync"],
        "server": server,
        "comparable": eligible,
        "trigger": full if eligible else [],
        "M": [n for n in full if rows[n]["M"]],
    }


def rank(rows, pool, budget):
    def ratio(n):
        return Fraction(rows[n]["hits"], rows[n]["periods"])

    ordered = sorted(pool, key=ratio, reverse=True)
    weights = previous.score._rank(rows, pool, min(budget, len(pool)))
    return {
        "ranks": {n: 1 + sum(ratio(m) > ratio(n) for m in pool) for n in ordered},
        "picked": {n: str(w) for n, w in sorted(weights.items())},
    }


def views(rows):
    groups = pools(rows)
    count = len(groups["M"])
    return {
        policy: {
            arm: rank(rows, pool, count if policy == "matched" or arm == "M" else 1)
            for arm, pool in groups.items()
        }
        for policy in ("matched", "standalone")
    }


def stats(record, base, policy, arm):
    empty = []
    filtered = []
    selected = []
    noise = []
    certain = []
    total = hits = Fraction()
    for k, rows in record.items():
        row = rows[policy][arm]
        if not row["ranks"]:
            empty.append(k)
        if row["picked"]:
            selected.append(k)
            if not base[k]["cpu"]:
                noise.append(k)
        for n in base[k]["omitted_targets"]:
            if n not in row["ranks"]:
                filtered.append([k, n])
        for name, w in row["picked"].items():
            amount = Fraction(w)
            total += amount
            if name in base[k]["omitted_targets"]:
                hits += amount
                if amount == 1:
                    certain.append([k, name])
    need(total.denominator == 1)
    return {
        "alerts": int(total),
        "hits": str(hits),
        "false": str(total - hits),
        "certain": certain,
        "filtered": filtered,
        "selected": selected,
        "empty": empty,
        "no_cpu": noise,
    }


def summarize(record, base):
    result = {
        p: {a: stats(record, base, p, a) for a in ARMS}
        for p in ("matched", "standalone")
    }
    main = result["standalone"]["M"]
    equal = result["standalone"]["comparable"]
    expected = [[k, n] for k in sorted(base) for n in base[k]["omitted_targets"]]
    keep = (
        len(expected) >= 2
        and sorted(main["certain"]) == expected
        and Fraction(main["false"]) < Fraction(equal["false"])
    )
    return {"summary": result, "retain_direction": keep}


def collect():
    inputs = t.verified()
    record = {k: views(rows) for k, rows in inputs["cases"].items()}
    before = previous.verified()["score"]["by_case"]
    for k, packet in record.items():
        need(packet["matched"]["all"]["picked"] == before[k]["rank"])
        need(sorted(packet["standalone"]["M"]["picked"]) == before[k]["picks"]["M"])
    return {"source": previous.DIGEST, "cases": record, **summarize(record, before)}


def verified():
    saved = h.get(DOC)
    need(h.digest(saved) == DIGEST == h.digest(collect()))
    return saved


if __name__ == "__main__":
    data = verified()
    print(h.encode(data["summary"]))
    print("retain_direction", data["retain_direction"])
