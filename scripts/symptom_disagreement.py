"""R243. Compare within-method and cross-method disagreement without assuming who is right."""

from __future__ import annotations

from scripts import symptom_holmes_score as holmes
from scripts import symptom_numbering as number

h, need = number.h, number.need
MODES = ("off", "repeat", "cross", "all")


def archive():
    number.check()
    holmes.check()
    original, _ = number.restored(h.get(number.DOC)["Q"])
    slots, labels = number.review.targets()
    groups = {
        "legacy": {k for k in slots if k.startswith("H")},
        "fresh": {k for k in slots if k.startswith("N")},
    }
    keep = labels["real"].copy()
    move = labels["history"] | labels["fresh"]
    plans = {
        s: {a.replace("C", "Q"): m for a, m in row.items() if a[0] in "BC"}
        for s, row in original.items()
    }
    other, _ = holmes.decisions(h.get(holmes.DOC))
    need(not slots.keys() & other.keys())
    slots.update(holmes.hm.eligible())
    groups.update(holmes.groups())
    plans.update(
        {s: {a: m for a, m in row.items() if a[0] in "BQ"} for s, row in other.items()}
    )
    tagged = holmes.categories()
    keep.update(tagged["real"])
    move.update(tagged["early"])
    need((len(keep), len(move), sum(map(len, slots.values()))) == (14, 17, 43))
    need(
        not keep & move
        and set().union(*groups.values()) == slots.keys() == plans.keys()
    )
    need(all(row.keys() == {"B1", "B2", "Q1", "Q2"} for row in plans.values()))
    truth = {key: False for key in keep}
    truth.update(dict.fromkeys(move, True))
    return slots, groups, plans, truth


def flag(left, right, ix, mode):
    need(mode in MODES)
    if left is None:
        return "first_missing", []
    if mode == "all":
        return "ok", ix.copy()
    if mode == "off":
        return "ok", []
    if right is None:
        return "peer_missing", []
    return "ok", [i for i in ix if (i in left) != (i in right)]


def evaluate(group, slots, plans, truth, first, rep, mode):
    need(first in ("B", "Q") and rep in (1, 2))
    other = "Q" if first == "B" else "B"
    primary = first + str(rep)
    secondary = first + str(3 - rep) if mode == "repeat" else other + str(rep)
    flags = set()
    wrong = set()
    missing = {}
    for s in sorted(group):
        ix = slots[s]
        if not ix:
            continue
        left = plans[s][primary]
        state, chosen = flag(left, plans[s][secondary], ix, mode)
        if state != "ok":
            missing[s] = state
        if left is None:
            continue
        flags.update((s, i) for i in chosen)
        for i in ix:
            if (s, i) in truth and (i in left) != truth[s, i]:
                wrong.add((s, i))
    lost = {k for k in wrong if not truth[k]}
    omitted = wrong - lost
    return {
        "papers": len({s for s, _ in flags}),
        "flagged": len(flags),
        "unknown": len(flags - truth.keys()),
        "unnecessary": len(flags & truth.keys() - wrong),
        "errors": len(wrong),
        "caught": len(flags & wrong),
        "missed_withdrawals": sorted(omitted - flags),
        "missed_losses": sorted(lost - flags),
        "found": sorted(wrong & flags),
        "queue": sorted(flags),
        "invalid": missing,
    }


def summarize():
    slots, groups, plans, truth = archive()
    return {
        p: {
            a + str(rep): {
                m: evaluate(group, slots, plans, truth, a, rep, m) for m in MODES
            }
            for a in ("B", "Q")
            for rep in (1, 2)
        }
        for p, group in groups.items()
    }


if __name__ == "__main__":
    print(h.encode(summarize()))
