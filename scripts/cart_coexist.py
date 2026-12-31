"""R436. Bound same-GET co-occurrence of two serial client RPC waits."""

from scripts import cart_switch_bounds as archive

edges, h, need = archive.edges, archive.h, archive.need
DOC = archive.DOC.with_name("CART_COEXIST.json")
DIGEST = "19b54e06d82bd183bfde311d9319702cc9265abc048f49ea3f4d51b44852ea2d"
MS = 1_000_000
SLOW = 180 * MS
LEVELS = (25, 50, 100)


def project(row, obs):
    window = row["window"]
    cap = 30 if archive.r.grade.ORDER[window - 1] == "A" else 300
    post, outer, total, errors = obs
    need(total == post + outer and min(outer, post) > 0)
    item = {
        "window": window,
        "seq": row["seq"],
        "cap": cap,
        "outer_ns": outer,
        "invalid": bool(row.get("invalid")),
    }
    if item["invalid"]:
        need(errors and "GET" not in row)
        return item
    need(not errors and row["http_ns"] == [post, outer])
    path = row["GET"]
    waits = edges.inspect(path, "GET")
    [(parent, _, start, end)] = [entry for entry in path if entry[1] == "GET"]
    need(parent == start == 0)
    [(a, _, i, j)] = [entry for entry in path if entry[1] == "GetCart"]
    [(b, _, k, l)] = [entry for entry in path if entry[1] == "ListRecommendations"]
    need(
        1 <= a == b <= len(path)
        and path[a - 1] == [0, "GET", 0, end]
        and 0 <= i < j <= k < l <= end
    )
    need(waits == {"read": j - i, "recommend": l - k})
    return {**item, "parent_ns": end, "read": [i, j], "recommend": [k, l]}


def judge(row, ms):
    need(ms in LEVELS)
    if row["invalid"]:
        return None
    start, end = row["read"]
    begin, finish = row["recommend"]
    parent = row["parent_ns"]
    need(0 <= start < end <= begin < finish <= parent)
    cart, main = end - start, finish - begin
    eligible = main >= SLOW and 2 * main > parent
    hit = eligible and cart >= ms * MS
    return {
        "eligible": eligible,
        "hit": hit,
        "cart_ns": cart,
        "main_ns": main,
        "residual_ns": parent - cart,
        "below": hit and parent - cart < SLOW,
    }


def summarize(rows, ms):
    known = []
    unknown = []
    qualified = []
    hits = []
    below = []
    outer_conflicts = []
    for row in rows:
        pos = [row["window"], row["seq"]]
        v = judge(row, ms)
        if v is None:
            unknown.append(row)
            continue
        known.append(pos)
        if row["parent_ns"] > row["outer_ns"]:
            outer_conflicts.append(pos)
        if v["eligible"]:
            qualified.append(pos)
        if v["hit"]:
            hits.append(pos)
        if v["below"]:
            below.append(pos)
    maybe = sum(r["outer_ns"] >= SLOW + ms * MS for r in unknown)
    return {
        "total": len(rows),
        "known": len(known),
        "unknown": len(unknown),
        "qualified": len(qualified),
        "confirmed": len(hits),
        "first": hits[0] if hits else None,
        "windows": sorted({i for i, _ in hits}),
        "below": below,
        "outer_conflicts": outer_conflicts,
        "possible": len(hits) + len(unknown),
        "possible_with_clock_bound": len(hits) + maybe,
    }


def collect():
    archive.verified()
    paths = edges.verified()
    observations = h.get(archive.DOC)["observations"]
    rows = [project(row, obs) for row, obs in zip(paths, observations, strict=True)]
    need(len(rows) == 192 and sum(x["invalid"] for x in rows) == 4)
    groups = {"all": rows}
    for field, values in (("cap", (30, 300)), ("window", range(1, 9))):
        for i in values:
            selection = [r for r in rows if r[field] == i]
            need(len(selection) == (24 if field == "window" else 96))
            groups[field + str(i)] = selection
    return {
        "source": archive.DIGEST,
        "path": edges.DIGEST,
        "rows": rows,
        "groups": {
            k: {str(ms): summarize(group, ms) for ms in LEVELS}
            for k, group in groups.items()
        },
    }


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST == h.digest(collect()))
    return obj


if __name__ == "__main__":
    d = verified()
    print(h.encode(d["groups"]["all"]))
