"""R297. Two blinded model readings of the service/quote/gap/request excerpts.

G, A and U are independent: evidentiary gap, discriminating action, worth
showing a reviewer. Use U only for the random dropped-item audit. This is
not a ground truth for the other reports or for the truth of the gap.
"""

from scripts import unprompted_score as score

need, h = score.need, score.h
# Raw independent votes. Each reader saw the shuffled four fields without
# report key, original label, grade, ranking or knowledge of screen membership.
NOTES = {
    "fc720d484e": ("010", "001"),
    "cfd38008c1": ("111", "101"),
    "7d87c5cbca": ("111", "111"),
    "9d904df08a": ("100", "101"),
    "f9c5924392": ("111", "111"),
    "1d3713b33c": ("111", "111"),
    "a7ea02ab4a": ("111", "111"),
    "fb00aefc51": ("111", "111"),
    "74b912dd2a": ("111", "111"),
    "d49177ec77": ("111", "111"),
    "f130fd6a9e": ("111", "111"),
    "78b96bca03": ("100", "101"),
    "bd7e5dced9": ("111", "111"),
    "4c76b036db": ("111", "111"),
    "8ddb666ccc": ("111", "111"),
    "504e51f455": ("111", "111"),
    "00eeea5d6a": ("111", "111"),
    "8c8b12267f": ("111", "001"),
    "a3ec054e18": ("111", "111"),
    "508fd75046": ("111", "111"),
    "9f9706acd9": ("111", "111"),
    "36eb490d04": ("111", "111"),
}


def summary(data, old):
    meta = data["summary"]
    roster = meta["roster"]
    need(
        set(roster) == set(NOTES)
        and len(set(map(tuple, roster.values()))) == len(roster)
    )
    details = {}
    lost = []
    for code, (j, rank) in roster.items():
        two = NOTES[code]
        need(len(two) == 2 and all(len(r) == 3 and set(r) <= {"0", "1"} for r in two))
        s, rep = data["jobs"][j]
        row = data["rows"][j]["marks"][rank - 1]
        if s not in score.u.TARGETS:
            need(not score.u.in_c(old["papers"][s]["list"], row["service"]))
            lost.append((s, two))
            continue
        target = next(
            t
            for name, t, reason, *_ in score.review.REVIEW
            if name == s and reason == "object"
        )
        passage, item = score.references(old, s, target)
        note = details.setdefault(s, {}).setdefault(
            str(rep), {"service": [], "passage_only": [], "item_only": [], "full": []}
        )
        where = row["location"]
        if score.intersects(where, passage):
            note["passage_only"].append(rank)
        if score.intersects(where, item):
            note["item_only"].append(rank)
        if row["service"] == target:
            gap, action = (sum(r[i] == "1" for r in two) for i in (0, 1))
            note["service"].append([rank, gap, action])
            if rank in note["passage_only"] and gap == action == 2:
                note["full"].append(rank)
    # Sort by alert rank, not by anonymous audit order.
    for pairs in details.values():
        for row in pairs.values():
            for items in row.values():
                items.sort()
    return {
        "details": details,
        "lost": len(lost),
        "reports": len({s for s, _ in lost}),
        "both_useful": sum(a[2] == b[2] == "1" for _, (a, b) in lost),
        "useful_split": sum(a[2] != b[2] for _, (a, b) in lost),
    }


def check():
    return summary(score.check(), h.get(score.a.DOC))


if __name__ == "__main__":
    print(h.encode(check()))
