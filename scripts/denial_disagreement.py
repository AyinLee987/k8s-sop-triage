"""R444. Measure when disagreement identifies new shared denials, not fault truth."""

from collections import Counter
from fractions import Fraction
from math import comb

from scripts import exclusion_names_expanded as names

h, need, prev = names.h, names.need, names.prev
DOC = names.DOC.with_name("DENIAL_DISAGREEMENT.json")
DIGEST = "abc7a6536b8b5ba1a7e11e88dac18344b36a8e948c3c4be97d661d6277ebf209"
METHODS = ("original", "cross", "different", "shared", "literal")


def inside(mention, loc):
    return isinstance(loc, list) and loc[0] <= mention[1] < mention[2] <= loc[1]


def choices(rows, method):
    """Return the exact mention that licenses each extra name. Never see labels."""
    need(method in METHODS)
    updated = []
    for r in rows:
        picked = []
        for mention in r["mentions"]:
            if method == "original" or mention[0] == r["pick"]:
                continue
            if method == "literal" or any(
                p["read"] != r["read"]
                and p["paper"] == r["paper"]
                and inside(mention, p["loc"])
                and mention in p["mentions"]
                and (method == "shared" or r["pick"] != p["pick"])
                and (method != "cross" or p["pick"] == mention[0])
                for p in rows
            ):
                picked.append(mention)
        updated.append(
            {
                **r,
                "shown": list(dict.fromkeys([r["pick"], *[m[0] for m in picked]])),
                "extras": picked,
            }
        )
    return updated


def references(pairs):
    """Other reader, other task. Retain non-matches for the missed-reference audit."""
    out = {}
    for n in names.SERVICES:
        views = [
            [
                (q, b)
                for service, k, q, b in (marks or [])
                if service == n and k == "whole"
            ]
            for marks in pairs
        ]
        common = [
            [max(x[0], y[0]), min(x[1], y[1])]
            for x, _ in views[0]
            for y, _ in views[1]
            if prev.intersects(x, y)
        ]
        if any(b is not None for view in views for _, b in view):
            state = "counter"
        elif common:
            state = "reference"
        elif any(views):
            state = "split"
        else:
            state = "unverified"
        out[n] = (state, common if state == "reference" else [])
    return out


def match(row, n, spans):
    if row["pick"] == n:
        return any(prev.intersects(row["loc"], s) for s in spans)
    return any(m[0] == n and inside(m, s) for m in row["extras"] for s in spans)


def diagnose(rows, ref):
    base = {r["pick"] for r in rows}
    candidates = {n for r in rows for n in r["shown"]}
    known = {n for n, (_, spans) in ref.items() if spans}
    covered = {n for n in candidates if any(match(r, n, ref[n][1]) for r in rows)}
    found = sorted(covered - base)
    added = {
        n: ("found" if n in found else "elsewhere" if n in known else ref[n][0])
        for n in sorted(candidates - base)
    }
    return {
        "original": sorted(base),
        "added": added,
        "items": sum(len(r["shown"]) for r in rows),
        "expanded": sum(bool(r["extras"]) for r in rows),
        "known": sorted(known),
        "covered": sorted(covered),
        "new": found,
        "old_name_gain": sorted(covered & base),
        "lost": sorted(known - covered),
    }


def lottery(pool, successes, k):
    need(0 <= successes <= pool and 0 <= k <= pool)
    return 1 - Fraction(comb(pool - successes, k), comb(pool, k))


def compare(details, broad):
    counts = Counter()
    expected = Fraction()
    for s, row in details.items():
        size = len(broad[s]["added"])
        success = len(broad[s]["new"])
        k = len(row["added"])
        need(
            set(row["added"]) <= set(broad[s]["added"])
            and set(row["new"]) <= set(broad[s]["new"])
        )
        probability = lottery(size, success, k)
        row["random"] = [probability.numerator, probability.denominator]
        expected += probability
        counts.update(row["added"].values())
        counts["references"] += len(row["known"])
        counts["covered"] += len(row["covered"])
        counts["named_covered"] += len(row["old_name_gain"])
        counts["gains"] += bool(row["new"])
        counts["adds"] += k
        counts["items"] += row["items"]
        counts["expanded"] += row["expanded"]
        if size == 0:
            counts["empty_pool"] += 1
        elif k == size:
            counts["take_all"] += 1
        elif not k:
            counts["take_none"] += 1
        else:
            counts["subset"] += 1
        counts["tie"] += int(bool(row["new"])) == probability
    return {
        "counts": dict(counts),
        "expected": [expected.numerator, expected.denominator],
        "better": counts["gains"] > expected,
    }


def calculate():
    source = names.verified()
    base = prev.check()
    data = h.get(prev.a.DOC)
    need(h.digest(data) == prev.a.DIGEST)
    rows = names.build(base, source["tokens"])
    papers = sorted({r["paper"] for r in rows})
    extra = sorted(set(papers) - prev.u.TARGETS)
    need(len(extra) == 18)
    votes = {
        s: references(
            [
                data["readings"][j]["marks"]
                for j, (p, _) in data["jobs"].items()
                if s == p
            ]
        )
        for s in extra
    }
    targets = {
        s: (n, prev.references(data, s, n)[0])
        for s, n, why, *_ in prev.review.REVIEW
        if why == "object"
    }
    result = {}
    for method in METHODS:
        selected = choices(rows, method)
        known = {
            j: [
                r["rank"]
                for r in selected
                if r["job"] == j and match(r, targets[s][0], [targets[s][1]])
            ]
            for j, (s, _) in base["jobs"].items()
            if s in targets
        }
        pairs = len({(r["paper"], n) for r in selected for n in r["shown"]})
        items = sum(len(r["shown"]) for r in selected)
        details = {
            s: diagnose([r for r in selected if r["paper"] == s], votes[s])
            for s in extra
        }
        result[method] = {
            "regression": known,
            "pairs": pairs,
            "items": items,
            "details": details,
        }
        if method in ("original", "literal"):
            expected = source["result"]["scores"][method]
            need(
                known == expected["hits"]
                and pairs == expected["union"]["pairs"]
                and items == expected["union"]["items"]
            )
    for v in result.values():
        v["comparison"] = compare(v["details"], result["literal"]["details"])
        for s, d in v["details"].items():
            need(set(result["original"]["details"][s]["covered"]) <= set(d["covered"]))
    main = result["different"]
    keep = (
        all(main["regression"].values())
        and main["pairs"] <= 140
        and main["comparison"]["better"]
        and main["comparison"]["counts"]["gains"] >= 3
    )
    return {"parent": names.DIGEST, "methods": result, "keep": keep}


def verified():
    doc = h.get(DOC)
    need(h.digest(doc) == DIGEST and doc == calculate())
    return doc


if __name__ == "__main__":
    for method, result in verified()["methods"].items():
        print(method, result["pairs"], result["items"], result["comparison"])
