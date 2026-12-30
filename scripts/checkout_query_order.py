"""R301. Which one-detail actions dominate using only the pre-query log differences?"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from scripts import checkout_handoff as trial

b, h, need = trial.b, trial.h, trial.need
DOC = Path(__file__).resolve().parents[1] / "docs" / "CHECKOUT_QUERY_ORDER.json"
DIGEST = "da3cd7c3a40b233dec7915eadb6954944e4c3dead07eee87996d80244db03827"


def cells(p, t, eps, c, m, limit):
    def read(c1, m1):
        bounds = b.bounds(p, t, c1, m1, eps)
        need(bounds is not None)
        return "".join(
            "+" if lo >= limit else "-" if hi is not None and hi < limit else "?"
            for lo, hi in bounds
        )

    return read(c, None), read(None, m)


def worlds(p, t, eps, limit):
    """One feasible B,C,E,R,D per pair of answer keys. Units are integral.

    With U=P+eps, L=max(0,T-eps), V=min(U,T+eps), a pair c,m
    is feasible iff c+m<=U and c<=U-L (provided V>=L). Extra B
    can always satisfy the P lower bound. For a given m, R may
    absorb part or all of T. The joint c,m region is downward closed.
    Only test the smallest integer in each rectangle of constant keys.
    """
    need(type(eps) is int and eps >= 0 and type(limit) is int and limit > 0)
    need((p is None) == (t is None))
    if p is None:
        return {
            cells(p, t, eps, c, m, limit): [0, c, m, 0, 0]
            for c in (0, limit)
            for m in (0, limit)
        }
    need(type(p) is type(t) is int)
    u = p + eps
    lo = max(0, t - eps)
    hi = min(u, t + eps)
    if hi < lo:
        return {}
    # C fixed: E can reach U-c-L; R can reach min(V,U-c).
    cs = {0, limit, u - lo - limit + 1, u - limit + 1}
    # M fixed: C can reach U-max(m,L); E is in [max(0,m-V),min(m,U-L)],
    # R in [max(0,m-(U-L)),min(m,V)]. Include equality on the slow side.
    ms = {0, limit, u - limit + 1, hi + limit, u - lo + limit}
    result = {}
    for c in sorted(cs):
        for m in sorted(ms):
            if not (0 <= c <= u - lo and 0 <= m <= u - c):
                continue
            r = max(0, lo - (u - c - m))
            d = lo - r
            before = max(0, p - eps - c - m - d)
            vec = [before, c, m - r, r, d]
            need(min(vec) >= 0 and abs(sum(vec) - p) <= eps and abs(r + d - t) <= eps)
            key = cells(p, t, eps, c, m, limit)
            result.setdefault(key, vec)
    return result


def pairs(p, t, eps, limit):
    return set(worlds(p, t, eps, limit))


def known(key):
    return frozenset(i for i, x in enumerate(key) if x != "?")


def compare(matches):
    """Report a strict improvement somewhere with weak dominance everywhere."""
    need(matches)
    sets = [(known(x), known(y)) for x, y in matches]

    def wins(scale):
        z = [(scale(x), scale(y)) for x, y in sets]
        for a, k in enumerate("CM"):
            if all(v[a] >= v[1 - a] for v in z) and any(v[a] > v[1 - a] for v in z):
                return k
        return "tie" if all(x == y for x, y in z) else "mixed"

    single = {
        a: any(len(v[i]) == 3 and len(v[1 - i]) < 3 for v in sets)
        for i, a in enumerate("CM")
    }
    return {
        "preserve": wins(lambda s: s),
        "count": wins(len),
        "all": wins(lambda s: len(s) == 3),
        "opposite": all(single.values()),
    }


def suggest(base, relations, choice, criterion):
    need(choice in trial.CHOICES and criterion in ("preserve", "count", "all"))
    if choice == "logs" or "?" not in base:
        return "logs"
    win = relations[criterion]
    return win if win in ("C", "M") else choice


def before(p, t, ms):
    eps = ms * b.MS
    w = worlds(p, t, eps, b.LIMIT)
    base = b.states(b.bounds(p, t, None, None, eps))
    rel = compare(w)
    return {
        "base": base,
        "relations": rel,
        "possible": [[a, z, *w[a, z]] for a, z in sorted(w)],
    }


def derive():
    raw = trial.cohort()
    result = {}
    for ms in (0, 20, 50):
        rows = [before(v["P"], v["T"], ms) for _, v in sorted(raw.items())]
        counts = {
            k: dict(Counter(str(r["relations"][k]) for r in rows))
            for k in rows[0]["relations"]
        }
        result[str(ms)] = {"counts": counts, "rows": rows}
    return result


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data == derive())
    return data


if __name__ == "__main__":
    print(h.encode({k: v["counts"] for k, v in check().items()}))
