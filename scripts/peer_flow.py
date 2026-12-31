"""R413. Compare completed-call counts with a frozen pre-window share at each peer."""

from fractions import Fraction

from scripts import telecom_coverage as source

h, need = source.h, source.need
DOC = source.DOC.with_name("PEER_FLOW.json")
DIGEST = "c461a49b4819899322e83ba6ea10a9d9661f3c5d4f9025ba35b964d7c67c6f88"
METHODS = ("peer", "global", "raw", "volume")


def ratio(value):
    return [value.numerator, value.denominator] if value is not None else None


def compare(edges):
    """Build the two endpoint views without assigning either one fault status."""
    adj = {}
    n0, n1 = 0, 0
    for a, b, x, y in edges:
        need(a and b and a != b and all(type(k) is int and k >= 0 for k in (x, y)))
        need(b not in adj.setdefault(a, {}))
        adj[a][b] = adj.setdefault(b, {})[a] = (x, y)
        n0 += x
        n1 += y
    sums = {
        i: [sum(p[j] for p in links.values()) for j in (0, 1)]
        for i, links in adj.items()
    }
    rows = {}
    for a, links in sorted(adj.items()):
        before, after = sums[a]
        if before < 10:
            continue
        support = 0
        expected = Fraction()
        new = []
        unseen = []
        shares = {}
        dropped = []
        for b, (x, y) in sorted(links.items()):
            u, v = sums[b]
            if not u:
                unseen.append(b)
                continue
            if not x and y:
                new.append(b)
            share = Fraction(x, u)
            shares[b] = ratio(share)
            expected += v * share
            if u > x:
                support += x
            if y < x and y < v * share:
                dropped.append(b)
        forecasts = {
            "peer": None if unseen else expected,
            "global": Fraction(before * n1, n0),
            "raw": Fraction(before),
        }
        ranks = {}
        for m, p in forecasts.items():
            ranks[m] = (
                ratio(1 - after / p) if p and after < before and p > after else None
            )
        ranks["volume"] = ratio(before)
        rows[a] = {
            "totals": [before, after],
            "shares": shares,
            "other_support": ratio(Fraction(support, before)),
            "neighbors": sum(x > 0 for x, y in links.values()),
            "new_link": new,
            "unseen_peer": unseen,
            "drops": dropped,
            "expected": {k: ratio(v) for k, v in forecasts.items()},
            "rank": ranks,
            "common": all(forecasts.values()),
        }
    return rows


def decide(rows):
    selected, ties = {}, {}
    for m in METHODS:
        eligible = {
            k: Fraction(*v["rank"][m])
            for k, v in rows.items()
            if v["rank"][m] is not None
        }
        best = max(eligible.values(), default=None)
        ids = sorted(k for k, v in eligible.items() if v == best)
        selected[m] = ids[0] if len(ids) == 1 else None
        if len(ids) > 1:
            ties[m] = ids
    return selected, ties


def page(edges):
    rows = compare(edges)
    full, ties = decide(rows)
    common, other = decide({k: v for k, v in rows.items() if v["common"]})
    return {
        "all": full,
        "common": common,
        "ties": {"all": ties, "common": other},
        "rows": rows,
    }


def collect():
    pages = {k: page(v["pairs"]) for k, v in source.verified()["windows"].items()}
    # Rank on exact fractions. Store readable numbers for the two derived fields.
    for group in pages.values():
        for row in group["rows"].values():
            for field in ("expected", "rank"):
                row[field] = {
                    m: round(v[0] / v[1], 12) if v else None
                    for m, v in row[field].items()
                }
    return {
        "source": source.DIGEST,
        "pages": pages,
    }


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data == collect())
    return data
