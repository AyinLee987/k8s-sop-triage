"""R188. Compare independently located, deidentified evidence before unblinding."""

from collections import Counter

from scripts import history_screen as screen

h, require = screen.h, screen.require
TAGS = ("prior", "secondary", "excluded", "uncertain", "internal")
KINDS = (
    "cart_error",
    "cart_slow",
    "catalog_error",
    "payment",
    "ad_slow",
    "ad_error",
    "client_slow",
    "client_error",
    "spikes",
)
VALID = TAGS[:3]


def matched(pairs, first, second):
    """The semantic matches are supplied by context review, never by service alone."""
    seen = [set(), set()]
    require(type(pairs) is list)
    for match in pairs:
        require(type(match) is list and len(match) == 4)
        kind, tag, a, b = match
        require(kind in KINDS and tag in TAGS)
        subjects = []
        for used, ids, labels in zip(seen, [a, b], [first, second], strict=True):
            require(type(ids) is list and ids and labels is not None)
            for i in ids:
                require(
                    type(i) is int and 1 <= i <= len(labels["items"]) and i not in used
                )
                used.add(i)
                item = labels["items"][i - 1]
                require(item["state"] == "absent" and item["early"] and item["current"])
                subjects.append(item["service"])
        require(len(set(subjects) - {"other"}) <= 1)
    return [len(s) for s in seen]


def reference(audit, comparisons):
    plan = screen.design(
        {(c, a) for c in screen.CASES for a in screen.old.AUTHORS.values()}
    )
    require(plan.keys() == audit.keys() and comparisons.keys() <= set(list(plan)[:36]))
    slots = {v: s for s, v in plan.items()}
    rows = {}
    for s, (c, a, rep) in plan.items():
        if rep != 1:
            continue
        left, right = [audit[slots[c, a, r]]["marks"] for r in (1, 2)]
        pairs = comparisons.get(s, [])
        matched(pairs, left, right)
        rows[s] = {"case": c, "author": a, "reads": [left, right], "match": pairs}
    return rows


def cite(r):
    if r is None:
        return
    require(r.keys() == {"items", "declared"})
    for mark in r["items"]:
        require(mark.keys() == {"service", "early", "current", "state"})
        require(
            mark["service"] in screen.SERVICES | {"other"}
            and mark["state"] in screen.STATES
        )
    locations = [mark[k] for mark in r["items"] for k in ("early", "current")]
    if r["declared"] != []:
        locations.append(r["declared"])
    for loc in locations:
        if loc is None:
            continue
        require(
            type(loc) is list and len(loc) == 2 and all(type(v) is int for v in loc)
        )
        require(loc[0] >= 0 and 8 <= loc[1] - loc[0] <= 220)


def count(rows):
    plan = screen.design(
        {(c, a) for c in screen.CASES for a in screen.old.AUTHORS.values()}
    )
    require(set(rows) == set(list(plan)[:36]))
    tags = Counter()
    labels = [Counter(), Counter()]
    counted = [0, 0]
    keep = set()
    for s, row in rows.items():
        require(row.keys() == {"case", "author", "reads", "match"})
        require((row["case"], row["author"], 1) == plan[s] and len(row["reads"]) == 2)
        for r, summary in zip(row["reads"], labels, strict=True):
            cite(r)
            if r is None:
                summary["missing"] += 1
            else:
                summary["verified"] += 1
                summary.update(m["state"] for m in r["items"])
                summary["invalid_quote"] += sum(
                    not (m["early"] and m["current"]) for m in r["items"]
                )
        counts = matched(row["match"], *row["reads"])
        for j, n in enumerate(counts):
            counted[j] += n
        for _, tag, _, _ in row["match"]:
            tags[tag] += 1
            if tag in VALID:
                keep.add(s)
    return {
        "reads": labels,
        "mapped": counted,
        "tags": tags,
        "drafts": len(keep),
        "scenes": len({rows[s]["case"] for s in keep}),
    }


# Context review after freezing the citation table. Coordinates are one-based.
# Check the same phenomenon, not just the service (e.g. FL10 payment).
REVEAL = {
    "02": ("cart_error", 3),
    "12": ("ad_slow", 2),
    "13": ("catalog_error", 2),
    "15": ("ad_slow", 3),
    "17": ("payment", 3),
    "22": ("cart_error", 3),
    "34": ("ad_slow", 2),
}


def compare(rows, routes):
    import csv

    result = count(rows)
    old = {}
    with routes.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            key = (row["case"], row["author"], int(row["item"]))
            require(old.setdefault(key, row["reference"]) == row["reference"])
    history = {k for k, v in old.items() if v == "history"}
    keys = set()
    breakdown = Counter()
    for slot, (phenomenon, index) in REVEAL.items():
        row = rows[slot]
        checks = [
            tag for k, tag, _, _ in row["match"] if k == phenomenon and tag in VALID
        ]
        require(len(checks) == 1)
        breakdown[checks[0]] += 1
        keys.add((row["case"], row["author"], index))
    require(keys <= history)
    return {
        **result,
        "listed": breakdown,
        "listed_scenes": len({k[0] for k in keys}),
        "earlier": len(history),
        "outside": sorted(history - keys),
    }


def read(folder):
    return compare(h.get(folder / "HISTORY_SCREEN.json"), folder / "HANDOFF_ROUTES.csv")


if __name__ == "__main__":
    from pathlib import Path

    print(h.encode(read(Path(__file__).resolve().parents[1] / "docs")))
