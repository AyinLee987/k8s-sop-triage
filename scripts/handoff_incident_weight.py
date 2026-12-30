"""R288. Account for repeated incidents, untouched reports, manual review and unresolved moves."""

from __future__ import annotations

from collections import Counter, defaultdict
from fractions import Fraction

from scripts import handoff_forks_score as q
from scripts import handoff_referral as original

h, need = q.h, q.need
DOC = q.DOC.with_name("HANDOFF_INCIDENT_WEIGHT.json")
DIGEST = "47842fbdcec8535e5d26c0d8a1ec686f44aad5e72873a40b19cb57140ae09c32"
ARMS = ("original", "blind", "repeat", "verify", "legacy")
DROPPED = {"FV01", "FV08"}


def route(arm, proposal, peer):
    """A returned [] keeps the original. Never assume an outcome for a deferred edit."""
    need(arm in ARMS)
    if arm == "original":
        return [], False, 0
    for items in (proposal, peer):
        need(
            items is None
            or type(items) is list
            and all(type(i) is int and i in (2, 3) for i in items)
            and items == sorted(set(items))
        )
    if not proposal:
        return [], proposal is None, 1
    if arm == "blind":
        return list(proposal), False, 1
    supported = peer is not None and (
        proposal == peer if arm == "repeat" else set(proposal) <= set(peer)
    )
    return (list(proposal) if supported else []), not supported, 2


def weighted_delta(items):
    """Percentage point change, averaging paired report differences within each case first."""
    values = defaultdict(list)
    for name, old, new in items:
        need(type(name) is str and name and type(old) is bool and type(new) is bool)
        values[name].append(new - old)
    need(bool(values))
    diff = sum(Fraction(sum(x), len(x)) for x in values.values())
    return round(float(100 * diff / len(values)), 3)


def source():
    slots, groups, _, labels = q.previous.previous.archive()
    ids, book = q.book()
    blind = q.check()["score"]["cases"]
    checks = original.check()
    guard = original.e.check()["reads"]
    scope = original.s.check()["reads"]
    need(set(blind) == {k for k, v in slots.items() if v})
    need(
        [len(groups[k]) for k in ("legacy", "fresh", "formal", "pilot")]
        == [36, 6, 24, 18]
    )
    out = {}
    for k, ix in sorted(slots.items()):
        case = ids.get(k, k[:4])
        (group,) = [g for g, v in groups.items() if k in v]
        row = {
            "case": case,
            "source": group,
            "eligible": ix,
            "truth": {str(i): labels.get((k, i)) for i in ix},
            "versions": {
                ",".join(map(str, move)): v for (s, move), v in book.items() if s == k
            },
        }
        if ix:
            need(blind[k]["case"] == case)
            row["hidden"] = blind[k]["methods"]["hidden"]["end"]
            row["G"] = [r["results"]["G"][k]["action"] for r in guard]
            row["S"] = [r["results"]["S"][k]["action"] for r in scope]
            for i in range(2):
                prior = checks[i]["guard"]["table"][k]
                need(
                    original.record(
                        "guard",
                        {j: labels.get((k, j)) for j in ix},
                        row["S"][i],
                        row["G"][i],
                    )
                    == prior
                )
        out[k] = row
    return out


def assign(row, arm, swapped=False):
    if not row["eligible"] or arm == "original":
        return [([], False, 0), ([], False, 0)]
    initial = row["S"] if arm == "legacy" else row["hidden"]
    peer = row["G"][::-1] if swapped else row["G"]
    if arm == "repeat":
        peer = initial[::-1]
    return [route(arm, v, w) for v, w in zip(initial, peer, strict=True)]


def paper(row, arm, swapped=False):
    actions = assign(row, arm, swapped)
    before = row["versions"][""]

    def read(move):
        return row["versions"][",".join(map(str, move))]

    passes = [read(m) for m, _, _ in actions]
    stable = {k: all(p[k] for p in passes) for k in q.MEASURES}
    # Diagnostic lookup only. A live reviewer never gets the retrospective labels.
    restore_pending = all(
        read([i for i in m if row["truth"][str(i)] is not None])["single"]
        for m, _, _ in actions
    )

    def counts(ix):
        return [
            sum(row["truth"][str(i)] is label for i in ix)
            for label in (True, False, None)
        ]

    union = set(actions[0][0]) | set(actions[1][0])
    good, real, unknown = counts(union)
    return {
        "id": row["case"],
        "source": row["source"],
        "old": before,
        "new": stable,
        "restore_pending": restore_pending,
        "eligible": bool(row["eligible"]),
        "pass": [
            {
                **p,
                "calls": calls,
                "manual": int(manual),
                "edited": int(bool(move)),
                "extra": c[0],
                "real": c[1],
                "unknown": c[2],
            }
            for p, (move, manual, calls) in zip(passes, actions, strict=True)
            for c in [counts(move)]
        ],
        "changed": bool(union),
        "mismatch": actions[0][0] != actions[1][0],
        "manual": any(act[1] for act in actions),
        "items": [good, real, unknown],
    }


def paired(rows):
    data = [(x["id"], x["old"]["single"], x["new"]["single"]) for x in rows]
    up = sum(not a and b for _, a, b in data)
    down = sum(a and not b for _, a, b in data)
    clean = sum(
        not x["old"]["single"] and x["new"]["single"] and not any(x["items"][1:])
        for x in rows
    )
    return {
        "n": len(data),
        "tasks": len({v[0] for v in data}),
        "old": sum(v[1] for v in data),
        "single": sum(v[2] for v in data),
        "gain": up,
        "loss": down,
        "known_gain": clean,
        "known_gain_less_all_loss": clean - down,
        "with_pending_restored": sum(x["restore_pending"] for x in rows),
        "gain_requires_pending": sum(
            not x["old"]["single"] and x["new"]["single"] and not x["restore_pending"]
            for x in rows
        ),
        "macro_delta_pp": weighted_delta(data),
    }


def total(rows):
    need(len(rows) > 0)
    return {
        **paired(rows),
        "v4": sum(x["new"]["v4"] for x in rows),
        "strict": sum(x["new"]["strict"] for x in rows),
        "eligible": sum(x["eligible"] for x in rows),
        "ever_changed": sum(x["changed"] for x in rows),
        "changed_differently": sum(x["mismatch"] for x in rows),
        "ever_manual": sum(x["manual"] for x in rows),
        "moved_once_or_more": [sum(x["items"][i] for x in rows) for i in range(3)],
        "runs": [
            {k: sum(x["pass"][rep][k] for x in rows) for k in rows[0]["pass"][rep]}
            for rep in (0, 1)
        ],
    }


def summarize(records, arm, swapped=False):
    cases = sorted({r["case"] for r in records.values()})
    rows = {k: paper(r, arm, swapped) for k, r in records.items()}
    values = list(rows.values())
    others = [r for r in values if r["id"] not in DROPPED]
    return {
        "all": total(values),
        "eligible": total([r for r in values if r["eligible"]]),
        "outside": total(others),
        "sources": {
            group: total([r for r in values if r["source"] == group])
            for group in sorted({r["source"] for r in values})
        },
        "by_case": {c: paired([r for r in values if r["id"] == c]) for c in cases},
        "without": {c: paired([r for r in values if r["id"] != c]) for c in cases},
        "true_loss": [k for k, r in rows.items() if r["items"][1]],
        "pending_moved": [k for k, r in rows.items() if r["items"][2]],
        "requires_pending": [
            k
            for k, r in rows.items()
            if not r["old"]["single"]
            and r["new"]["single"]
            and not r["restore_pending"]
        ],
    }


def evaluate(records):
    need(
        len(records) == 84 and sum(len(x["versions"]) for x in records.values()) == 137
    )
    need(len({x["case"] for x in records.values()}) == 18)
    need(
        Counter(v for r in records.values() for v in r["truth"].values())
        == {True: 17, False: 14, None: 12}
    )
    for r in records.values():
        need(len(r["versions"]) == 2 ** len(r["eligible"]))
        if r["eligible"]:
            for key in ("G", "S", "hidden"):
                need(
                    len(r[key]) == 2
                    and all(v is None or set(v) <= set(r["eligible"]) for v in r[key])
                )
    arms = {a: summarize(records, a) for a in ARMS}
    before = arms["original"]
    need(before["all"]["single"] == 41 and before["eligible"]["single"] == 5)
    need(
        [before["sources"][k]["single"] for k in ("legacy", "fresh", "formal", "pilot")]
        == [20, 3, 11, 7]
    )
    need([r["single"] for r in arms["legacy"]["all"]["runs"]] == [43, 44])
    need([r["manual"] for r in arms["legacy"]["all"]["runs"]] == [12, 10])
    hidden = arms["blind"]["eligible"]
    need(
        [hidden[m] for m in q.MEASURES] == [16, 17, 15]
        and hidden["moved_once_or_more"][1:] == [1, 4]
    )
    return {
        "arms": arms,
        "swapped": {
            a: {
                k: v
                for k, v in summarize(records, a, True).items()
                if k in ("all", "outside", "true_loss", "pending_moved")
            }
            for a in ("verify", "legacy")
        },
    }


def recover():
    records = source()
    return {"input_sha": h.digest(records), **evaluate(records)}


def check():
    published = h.get(DOC)
    need(h.digest(published) == DIGEST and recover() == published)
    return published


if __name__ == "__main__":
    for name, entry in check()["arms"].items():
        print(name, h.encode(entry["all"]))
