"""R437. Select GET details before opening the cart client span."""

from scripts import cart_coexist as source

h, need, MS = source.h, source.need, source.MS
DOC = source.DOC.with_name("CART_REVIEW_PLAN.json")
DIGEST = "2f65670466a9903392cec778afa1821fba92d86dc5cd200b64567f9befbed93f"


def visible(row):
    # Do not test GET ancestry or validity through any hidden child.
    parent = [(i, v) for i, v in enumerate(row.get("GET", []), 1) if v[1] == "GET"]
    primary = [v for v in row.get("GET", []) if v[1] == "ListRecommendations"]
    if len(parent) != 1 or len(primary) != 1:
        return None
    index, (root, _, zero, total) = parent[0]
    ref, _, begin, end = primary[0]
    if not (root == zero == 0 and ref == index and 0 <= begin < end <= total):
        return None
    return [total, begin, end]


def select(fields):
    if fields is None:
        return {"U": None, "P": None}
    total, begin, end = fields
    need(0 <= begin < end <= total)
    return {"U": total - (end - begin), "P": begin}


def freeze(rows):
    views = []
    for row in rows:
        fields = visible(row)
        limits = select(fields)
        views.append(
            {
                "window": row["window"],
                "seq": row["seq"],
                "fields": fields,
                "bounds": limits,
                "open": {
                    str(ms): {m: v is None or v >= ms * MS for m, v in limits.items()}
                    for ms in source.LEVELS
                },
            }
        )
    return views


def collect():
    doc = h.get(source.edges.DOC)
    need(h.digest(doc) == source.edges.DIGEST)
    rows = freeze(doc["rows"])
    need(
        [(r["window"], r["seq"]) for r in rows]
        == [(i, n) for i in range(1, 9) for n in range(1, 25)]
    )
    return {"source": source.edges.DIGEST, "rows": rows}


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST == h.digest(collect()))
    return data
