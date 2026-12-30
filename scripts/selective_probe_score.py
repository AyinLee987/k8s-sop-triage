"""R313. Compare whole reports and exact equal-volume assignment to a second reader."""

from __future__ import annotations

from collections import Counter
from fractions import Fraction
from itertools import combinations

from scripts import priority_review_score as paired
from scripts import selective_probe_sessions as sessions

h, need = sessions.h, sessions.need
CASES = sessions.CASES
ARMS = ("original", *sessions.base.ARMS)
NETWORK = {"FL10": 0, "FL08": 1, "FL07": 0}
DOC = paired.DOC.with_name("SELECTIVE_PROBE.json")
LOCK = paired.DOC.with_name("SELECTIVE_PROBE_INPUT.json")
LOCK_DIGEST = "c20bfa5d74db070fd1b1a3a05efbe6d632ea434f9c158918d1eb8348a578d73b"
DIGEST = "f82cb3267fd74404c9c3c88a5ebddd8250968d9c1ed165c53813b49af6dea536"


def load_inputs():
    data = h.get(LOCK)
    need(h.digest(data) == LOCK_DIGEST)
    check_schedule(data)
    return data


def check_schedule(lock):
    obs = lock["observations"]
    need(list(obs) == list(CASES) and lock["rule"] == sessions.rule() == sessions.RULE)
    need(lock["runner"] == sessions.audit.RUNNER)
    requested = set()
    for k, x in obs.items():
        truth = sessions.base.grade._truth(k)
        need(
            [i for i, t in enumerate(truth) if t["mechanism"] == "network"]
            == ([NETWORK[k]] if k in NETWORK else [])
        )
        absent = {"adservice"} if k == "FV08" else set()
        need(x["absent"] == sorted(absent))
        for view, choice in (("baseline", "before"), ("probe", "choices")):
            rows = x[view]["rows"]
            sessions.source.check_rows(rows)
            names = [(r["service"], r["container"]) for r in rows]
            need(names == sorted(set(names)))
            need(
                {s for s, _ in names}
                == sessions.source.SERVICES - (absent if view == "probe" else set())
            )
            need(x[choice] == sessions.audit.choose(x[view]))
        if x["observed"]["passed_to_grader"]:
            requested.update((k, arm, i) for arm in ARMS[1:] for i in (1, 2))
    jobs = lock["assignments"]
    need(len(jobs) == len(requested) and {tuple(j) for j in jobs.values()} == requested)


def read_votes(lock, ledger):
    check_schedule(lock)
    observed = lock["observations"]
    required = {
        (k, "original", 1)
        for k, v in observed.items()
        if v["observed"]["passed_to_grader"]
    }
    need(lock["assignments"].keys() == ledger["reviews"].keys())
    for j, row in ledger["reviews"].items():
        k, a, _i = task = lock["assignments"][j]
        mark = row["marks"]
        need(bool(row["issue"]) == (mark is None))
        if not mark:
            continue
        ids = (
            {f"E{z:02}" for z, _ in enumerate(observed[k]["probe"]["rows"], 1)}
            if a != "A"
            else set()
        )
        refs = mark["refs"]
        need(refs is None or (set(refs) <= ids and len(set(refs)) == len(refs)))
        required.add(tuple(task))
    reports = {tuple(v["job"]): v["roots"] for v in ledger["reports"]}
    need(reports.keys() == required and len(reports) == len(ledger["reports"]))
    planned = {(*key, z) for key in required for z in (1, 2)}
    need(
        {tuple(v) for v in ledger["jobs"].values()} == planned
        and len(ledger["jobs"]) == len(planned)
    )
    return sessions.base.grid(ledger["jobs"], ledger["grades"], cases=CASES)


def summarize(marks):
    need(set(marks) == set(CASES))
    cases = {}
    for k, m in marks.items():
        need(set(m) == set(ARMS))
        cases[k] = {}
        for arm, pairs in m.items():
            a = paired.paired_verdicts(k, pairs, copies=1 if arm == "original" else 2)
            a["positions"] = []
            for i in range(len(a["causes"])):
                positions = {
                    r["causes"][i][0] if r else None for pair in pairs for r in pair
                }
                a["positions"].append(
                    "missing"
                    if None in positions
                    else next(iter(positions))
                    if len(positions) == 1
                    else "split"
                )
            cases[k][arm] = a
    return cases


def totals(rows):
    return {
        "v4": dict(sorted(Counter(x["success"] for x in rows.values()).items())),
        "strict": dict(sorted(Counter(x["strict"] for x in rows.values()).items())),
        "missing": sum(x["missing"] for x in rows.values()),
        "judge_disagreements": sum(x["judge_disagreements"] for x in rows.values()),
        "copy_disagreements": sum(
            set(x["reports"]) == {"yes", "no"} for x in rows.values()
        ),
        "network": sum(rows[k]["success"] == "yes" for k in NETWORK),
        "endpoints": sum(rows[k]["positions"][i] == "对" for k, i in NETWORK.items()),
        **{
            axis: sum(g[axis] == "yes" for x in rows.values() for g in x["causes"])
            for axis in ("position", "mechanism", "credit")
        },
    }


def decision(cases, arm, selected):
    need(arm in ARMS and selected <= cases.keys())
    chosen = {k: v[arm if k in selected else "original"] for k, v in cases.items()}
    changes = paired.transitions(
        {k: {"old": v["original"], "new": chosen[k]} for k, v in cases.items()},
        "old",
        "new",
    )
    return {"total": totals(chosen), "vs_original": changes}


def exact(cases, arm, selected):
    actual = decision(cases, arm, selected)
    count = actual["total"]["v4"].get("yes", 0)
    pool = [decision(cases, arm, set(c)) for c in combinations(CASES, len(selected))]
    hist = Counter(x["total"]["v4"].get("yes", 0) for x in pool)

    def avg(values):
        return str(Fraction(sum(values), len(pool)))

    return {
        **actual,
        "same_volume": {
            "count": len(pool),
            "v4": [[k, hist[k]] for k in sorted(hist)],
            "mean": avg(n * qty for n, qty in hist.items()),
            "at_least": sum(qty for n, qty in hist.items() if n >= count),
            **{
                key: avg(len(x["vs_original"][key]) for x in pool)
                for key in (
                    "gain",
                    "loss",
                    "no_longer_stable",
                    "lost_causes",
                    "uncertain_causes",
                )
            },
        },
    }


def policies(cases, observations):
    result = {}
    for rule in ("failed", "slow"):
        selected = {k for k, v in observations.items() if len(v["choices"][rule]) == 1}
        result[rule] = {
            "selected": sorted(selected),
            "baseline": sorted(
                k for k, v in observations.items() if len(v["before"][rule]) == 1
            ),
            "multiple": sorted(
                k for k, v in observations.items() if len(v["choices"][rule]) > 1
            ),
            "BC": paired.transitions(
                {k: v for k, v in cases.items() if k in selected}, "B", "C"
            ),
            "arms": {a: exact(cases, a, selected) for a in ARMS[1:]},
        }
    return result


def endpoint_transitions(cases):
    by_before = {}
    for before in ("original", "A", "B"):
        grouped = {}
        for k, i in NETWORK.items():
            old = cases[k][before]["positions"][i]
            new = cases[k]["C"]["positions"][i]
            grouped[k] = [old, new]
        by_before[before] = grouped
    return by_before


def risk(ledger):
    """For non-network controls, explicit new network root labels require review."""
    tagged = {tuple(r["job"]): r["roots"] for r in ledger["reports"]}
    result = []
    unclear = []
    for k in CASES:
        if k in NETWORK:
            continue
        for i in (1, 2):
            b = tagged.get((k, "B", i))
            c = tagged.get((k, "C", i))
            if b is None or c is None:
                unclear.append([k, i])
                continue

            def targets(rows):
                return {tuple(v[0]) for v in rows if v[2] == "network"}

            for new in sorted(targets(c) - targets(b)):
                result.append([k, i, list(new)])
    return {"new_network_labels": result, "not_comparable": unclear}


def score(lock, ledger):
    marks = read_votes(lock, ledger)
    cases = summarize(marks)
    routes = policies(cases, lock["observations"])
    universal = {a: decision(cases, a, set(cases)) for a in ARMS}
    bc = paired.transitions(cases, "B", "C")
    usage = {}
    for arm in ARMS[1:]:
        ids = {j for j, (_, a, _) in lock["assignments"].items() if a == arm}
        chosen = {j: ledger["reviews"][j] for j in sorted(ids)}
        usage[arm] = {"all": paired.costs(chosen)}
        for name, policy in routes.items():
            usage[arm][name] = paired.costs(
                {
                    j: v
                    for j, v in chosen.items()
                    if lock["assignments"][j][0] in policy["selected"]
                }
            )
    c = routes["slow"]["arms"]["C"]
    yes = c["total"]["v4"].get("yes", 0)
    return {
        "cases": cases,
        "all": universal,
        "BC": bc,
        "endpoints": endpoint_transitions(cases),
        "routing": routes,
        "control_checks": risk(ledger),
        "stable_network_rescues": sorted(set(bc["gain"]) & NETWORK.keys()),
        "selective_counts_met": bool(
            len(routes["slow"]["selected"]) < len(CASES)
            and yes > universal["original"]["total"]["v4"].get("yes", 0)
            and yes >= universal["C"]["total"]["v4"].get("yes", 0)
            and yes > Fraction(c["same_volume"]["mean"])
        ),
        "cost": {"review": usage, "grade": paired.costs(ledger["grades"])},
    }


def recover(root):
    lock = load_inputs()
    data = sessions.execute(root, lock)
    return {"input_digest": LOCK_DIGEST, "data": data, "results": score(lock, data)}


def verified():
    saved = h.get(DOC)
    need(h.digest(saved) == DIGEST and saved["input_digest"] == LOCK_DIGEST)
    need(score(load_inputs(), saved["data"]) == saved["results"])
    return saved["results"]


if __name__ == "__main__":
    print(verified()["BC"])
