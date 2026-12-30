"""R285. A failed handoff needs an executable better suffix before blaming an action."""

from __future__ import annotations

from collections import Counter
from itertools import permutations

from scripts import monitor_branch_score as b

a, h, need = b.a, b.h, b.need
RULES = ("early", "late", "large")
LIMITS = (1, 3, None)
DOC = a.DOC.with_name("MONITOR_WITNESS.json")
DIGEST = "0f5c9d7916ad896855f57f4888bc25069fc43224b3ed85e0612e153c881a0bb1"


def options(n):
    pages = range(1, n + 1)
    return [(), *((x,) for x in pages), *permutations(pages, 2)]


def target(case, path):
    info = a.attribute(case, path)
    if info["blocked"]:
        return "blocked"
    step = info["lost"]
    return "step" + str(step) if step else "ok"


def replay(pages, path, probe, rule, limit):
    """Probe gets a tuple of one-based page IDs and returns whether both bounds match.
    Only the chosen path and its prefixes are observed without additional probes.
    """
    need(rule in RULES and (limit is None or type(limit) is int and limit >= 0))
    need(path in options(len(pages)))
    tried = []

    def finish(state, repair=None):
        return {
            "state": state,
            "repair": list(repair) if repair is not None else None,
            "probes": [list(x) for x in tried],
        }

    observed = {a.mask(path[:i]): probe(path[:i]) for i in range(len(path) + 1)}
    if observed[a.mask(path)]:
        return finish("ok")

    def order(i):
        number, _, cost, *_ = pages[i - 1]
        return (
            (-cost, number)
            if rule == "large"
            else ((-number if rule == "late" else number),)
        )

    for kept in range(min(1, len(path)), -1, -1):
        prefix = path[:kept]
        choices = sorted(
            (p for p in options(len(pages)) if p[:kept] == prefix),
            key=lambda p: tuple(order(i) for i in p[kept:]),
        )
        for p in choices:
            mask = a.mask(p)
            if mask not in observed:
                if limit is not None and len(tried) >= limit:
                    return finish("unknown")
                tried.append(p)
                observed[mask] = probe(p)
            if observed[mask]:
                return finish("step" + str(kept + 1), p)
    return finish("blocked")


def evaluate(case, path, truth, rule, limit):
    d = replay(case["pages"], path, lambda p: not a.loss(case, p), rule, limit)
    need(d["state"] in (truth, "unknown"))
    repair = d["repair"]
    if repair is not None:
        step = int(truth[-1])
        need(
            truth in ("step1", "step2")
            and repair[: step - 1] == list(path[: step - 1])
            and not a.loss(case, repair)
        )
        d["restored"] = a.effects(case, repair)[1:]
    else:
        need(d["state"] not in ("step1", "step2"))
    need(limit is not None or d["state"] == truth)
    return d


def cases():
    late = {**a.trial.archive(), **a.transfer.archive()}
    phase, early = b.t.first_gap.cohort()
    data = b.h.get(b.DOC)
    archive = h.get(a.DOC)
    need(
        phase == "first"
        and h.digest(archive) == a.DIGEST
        and h.digest(data) == b.DIGEST
    )
    branch = b.summarize(data)["cases"]
    last = {(name, arm): row for _, name, arm, row in archive}
    first = {(name, arm): r[arm] for name, r in branch.items() for arm in ("A", "B")}
    need(len(last) == 84 and len(first) == 12 and len(late) == 42 and len(early) == 6)
    for stage, inputs, records in [("late", late, last), ("early", early, first)]:
        for (name, arm), row in records.items():
            case = inputs[name]
            ids = {p[0]: i for i, p in enumerate(case["pages"], 1)}
            path = tuple(ids[i] for i in row["issued"])
            need(a.attribute(case, path)["lost"] == row["lost"])
            yield stage, name, arm, case, path


def row(case, path):
    truth = target(case, path)
    reads = {
        f"{rule}/{limit or 'full'}": evaluate(case, path, truth, rule, limit)
        for rule in RULES
        for limit in LIMITS
    }

    def calls(xs):
        return [case["pages"][i - 1][0] for i in xs]

    for rs in reads.values():
        rs["probes"] = [calls(p) for p in rs["probes"]]
        if rs["repair"] is not None:
            rs["repair"] = calls(rs["repair"])
    return {
        "path": calls(path),
        "truth": truth,
        "before": a.effects(case, path)[1:],
        "reads": reads,
    }


def fold(stats, item):
    truth = item["truth"]
    stats["reference"][truth] += 1
    last = "ok" if truth == "ok" else "step" + str(max(1, len(item["path"])))
    stats["last"]["correct" if last == truth else "wrong"] += 1
    for k, v in item["reads"].items():
        c = stats.setdefault(k, Counter())
        c["probes"] += len(v["probes"])
        c["peak"] = max(c["peak"], len(v["probes"]))
        c[truth if v["state"] == truth else "unknown_" + truth] += 1


def audit():
    results = []
    stats = {}
    seen = set()

    def totals(group):
        return stats.setdefault(group, {"reference": Counter(), "last": Counter()})

    for stage, name, arm, case, path in cases():
        item = row(case, path)
        fold(totals(stage), item)
        results.append([stage, name, arm, item])
        if (stage, name) in seen:
            continue
        seen.add((stage, name))
        for p in options(len(case["pages"])):
            fold(totals(stage + "_all"), row(case, p))
    return {"actual": results, "totals": stats}


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data == audit())
    return data
