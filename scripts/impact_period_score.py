"""R277. A referral does not qualify as an autonomous correction."""

from collections import Counter

from scripts import impact_period as q
from scripts import impact_split_score as spent

h, need = q.h, q.need
DOC = spent.DOC.with_name("IMPACT_PERIOD.json")
DIGEST = "dc4a1945f3648b9b1122b0789bfa47d452f0e30a6b2ac255bbdf30beb59a32c7"
STRATEGIES = ("leave", "all", "S", "extract", "guard")
ACTIONS = ("keep", "move", "review", "missing")


def actions(indices, direct, extract):
    out = {
        "leave": dict.fromkeys(indices, "keep"),
        "all": dict.fromkeys(indices, "move"),
    }
    moved = q.old.score.decode(indices, direct)
    out["S"] = {
        i: ("missing" if moved is None else "move" if i in moved else "keep")
        for i in indices
    }
    if extract is not None:
        entries = extract["evidence"]
        need([v[0] for v in entries] == list(indices))
        evidence = {i: (a, b) for i, a, b in entries}
    else:
        evidence = {}
    out["extract"] = {
        i: q.route(*evidence[i]) if i in evidence else "missing" for i in indices
    }
    # Reuse a single extraction for all changes proposed on this report.
    checks = out["guard"] = dict(out["S"])
    for i in moved or []:
        if i not in evidence:
            checks[i] = "missing"
        elif evidence[i][0]:
            checks[i] = out["extract"][i]
    return out


def summary(truth, guesses):
    need(guesses.keys() == truth.keys())
    counts = {k: Counter() for k in ["move", "keep", "unknown"]}
    exact = []
    first = []
    changed = []
    for s, labels in truth.items():
        pred = guesses[s]
        need(pred.keys() == labels.keys() and set(pred.values()) <= set(ACTIONS))
        expected = {
            i: "move" if b is True else "keep" if b is False else "unknown"
            for i, b in labels.items()
        }
        for i, key in expected.items():
            counts[key][pred[i]] += 1
            if pred[i] == "move":
                changed.append([s, i])
        if any(b is not None for b in labels.values()) and all(
            k == "unknown" or pred[i] == k for i, k in expected.items()
        ):
            exact.append(s)
        target = q.old.score.decision(labels, [])["target"]
        if (
            target
            and pred[target] == "move"
            and all(pred[i] == "keep" for i in labels if i < target)
        ):
            first.append(s)
    return {
        "counts": {k: dict(v) for k, v in counts.items()},
        "exact": sorted(exact),
        "first": sorted(first),
        "changes": sorted(changed),
    }


def both(truth, trials):
    out = {}
    for label, key in ((True, "move"), (False, "keep"), (None, "unknown")):
        items = [(s, i) for s, v in truth.items() for i, b in v.items() if b is label]
        table = Counter()
        for s, i in items:
            a, b = [trial[s][i] for trial in trials]
            table[
                a
                if a == b
                else ("missing_either" if "missing" in (a, b) else "disagree")
            ] += 1
        out[key] = dict(table)
    return out


def paired(truth, results, complete):
    base = set(results["S"]["exact"])
    out = {}
    for arm in ("extract", "guard"):
        other = set(results[arm]["exact"])
        out[arm] = {
            "gain": sorted((other - base) & complete),
            "loss": sorted((base - other) & complete),
        }
    out["complete_known"] = sum(
        s in complete and any(b is not None for b in v.values())
        for s, v in truth.items()
    )
    return out


def score(rows):
    jobs = q.design()
    need(rows.keys() == jobs.keys())
    all_truth = q.old.score.labels()[0]
    truth = {s: all_truth[s] for s in sorted(q.cases())}
    need(
        Counter(b for v in truth.values() for b in v.values())
        == {True: 16, False: 11, None: 10}
    )
    need(all(bool(v["issue"]) == (v["marks"] is None) for v in rows.values()))
    by_job = {tuple(value): rows[j] for j, value in jobs.items()}
    reads = []
    guesses = {a: [] for a in STRATEGIES}
    for rep in (1, 2):
        decisions = {}
        complete = set()
        extra = []
        for s, t in truth.items():
            d, e = [by_job[s, arm, rep]["marks"] for arm in q.ARMS]
            decisions[s] = actions(t, d, e)
            if d is not None and e is not None:
                complete.add(s)
            if d is not None and d["first"]:
                extra.append(s)
        results = {}
        for arm in STRATEGIES:
            actions_by_id = {s: v[arm] for s, v in decisions.items()}
            guesses[arm].append(actions_by_id)
            results[arm] = summary(truth, actions_by_id)
        reads.append(
            {
                "results": results,
                "additional": extra,
                "paired": paired(truth, results, complete),
            }
        )
    stable = {}
    for arm in STRATEGIES:
        stable[arm] = {
            "counts": both(truth, guesses[arm]),
            **{
                k: sorted(
                    set(reads[0]["results"][arm][k]) & set(reads[1]["results"][arm][k])
                )
                for k in ("first", "exact")
            },
        }
    return {
        "trials": reads,
        "stable": stable,
        "eligible": {
            "known": sum(
                any(b is not None for b in v.values()) for v in truth.values()
            ),
            "first": sum(
                bool(q.old.score.decision(v, [])["target"]) for v in truth.values()
            ),
        },
        "issues": {
            a: dict(
                Counter(rows[j]["issue"] for j, (_, k, _) in jobs.items() if k == a)
            )
            for a in q.ARMS
        },
    }


def recover(root):
    rows = q.execute(root)
    analysis = score(rows)
    folder = root / "period277a"
    jobs = q.design()
    usage = {
        k: spent.costs(
            folder,
            {
                j: rows[j]
                for j, (s, a, r) in jobs.items()
                if a == k
                or (
                    k == "extra"
                    and a == "extract"
                    and s in analysis["trials"][r - 1]["additional"]
                )
            },
        )
        for k in (*q.ARMS, "extra")
    }
    return {"rows": rows, "score": analysis, "usage": usage}


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data["score"] == score(data["rows"]))
    return data
