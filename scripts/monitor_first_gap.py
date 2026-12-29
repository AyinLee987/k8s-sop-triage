"""R227. First divergence from a full prefix and the available two-page actions."""

from __future__ import annotations

from collections import Counter

from scripts import monitor_restore_attribution as a

trial, h, need = a.trial, a.h, a.require
DOC = trial.ROOT / "MONITOR_FIRST_GAP.json"
DIGEST = "998945e5f8173467c9750c3430d055b6e3103fcac6c09c7e8b8d92282658ae67"


def archive():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    last = {**trial.archive(), **a.transfer.archive()}
    need(data.keys() == last.keys())
    for name, item in data.items():
        rows = item["observations"]
        need(rows and [x[0] for x in rows] == list(range(2, len(rows) + 2)))
        need(all(r[2:4] == r[5:] for r in rows[:-1]))
        at, *final = rows[-1]
        case = item["gap"]
        need(bool(case) == (final[1:3] != final[4:]))
        if case:
            need(final == case["states"][0] + case["states"][-1])
            need(case["ticket"] == last[name]["ticket"])
            need(all(row[1] <= at for row in case["pages"]))
            need(len(case["states"]) == (1 << len(case["pages"])))
        else:
            need(final == last[name]["states"][0] + last[name]["states"][-1])
    return data


def sensitive(case):
    """One first read, then success and failure among *distinct* unread pages."""
    ids = range(1, len(case["pages"]) + 1)
    result = []
    for i in ids:
        if not a.loss(case, (i,)):
            continue
        outcomes = {bool(a.loss(case, (i, j))) for j in ids if j != i}
        if outcomes == {True, False}:
            result.append(case["pages"][i - 1][0])
    return result


def cohort():
    early = {k: v["gap"] for k, v in archive().items() if v["gap"]}
    if sum(bool(sensitive(c)) for k, c in early.items() if k != "FV07-r3") >= 3:
        cases = early
        phase = "first"
    else:
        cases = {**trial.archive(), **a.transfer.archive()}
        phase = "last"
    eligible = {
        k: c for k, c in cases.items() if len(c["pages"]) >= 3 and a.loss(c, ())
    }
    need(any(sensitive(c) for c in eligible.values()))
    return phase, eligible


def choose(case, strategy):
    pages, states = case["pages"], case["states"]
    if strategy == "best":
        return a.score.best(case, 2)
    need(strategy in ("orders", "new"))
    mask = 0
    for _ in range(min(len(pages), 2)):
        if states[mask][1:] == states[-1][1:]:
            break

        def key(i, mask=mask):
            extra = states[mask | (1 << i)][0] - states[mask][0]
            return (
                -extra if strategy == "new" else 0,
                -pages[i][8],
                -pages[i][2],
                pages[i][0],
            )

        index = min((i for i in range(len(pages)) if not (mask & (1 << i))), key=key)
        mask |= 1 << index
    return mask


def summarize(data):
    counts = Counter()
    groups = {s: Counter() for s in ("orders", "new", "best")}
    for item in data.values():
        counts["batches"] += len(item["observations"])
        c = item["gap"]
        if not c:
            counts["no_gap"] += 1
            continue
        counts["triggered"] += 1
        counts["silent_alert"] += (
            max(c["states"][0][1:]) == 0 < max(c["states"][-1][1:])
        )
        counts["sensitive"] += bool(sensitive(c))
        counts["pages_" + str(len(c["pages"]))] += 1
        for s, tot in groups.items():
            mask = choose(c, s)
            row = a.score.describe(c, mask, None, simulated=True)
            for key in ("pages", "cost", "exact", "alert_returned"):
                tot[key] += row[key]
    return {
        "counts": dict(counts),
        "selection": {k: dict(v) for k, v in groups.items()},
    }


if __name__ == "__main__":
    print(h.encode(summarize(archive())))
    phase, cases = cohort()
    print(h.encode([phase, {name: sensitive(c) for name, c in cases.items()}]))
