"""R309. Locate observed service evidence and select one further read without a grade or answer."""

from __future__ import annotations

from collections import Counter, defaultdict
from fractions import Fraction

from scripts import harness_session as h
from scripts import priority_target as prev
from triage import cfs_citations, trajectory
from triage.redecision import require

follow = prev.grades.follow
DOC = prev.grades.grading.REPO / "docs" / "PRIORITY_VISIBILITY.json"
DIGEST = "fc7aed672775b703be4318a8125661fdf6178acbae0689ab2a441cd4cf5722cb"
POLICIES = ("most", "empty", "repeated")


def pick(logs, policy):
    require(policy in POLICIES)
    scores = {}
    for name, events in logs.items():
        c = Counter(row["state"] for row in events)
        if policy == "most":
            scores[name] = len(events)
        elif c["empty"] >= (1 if policy == "empty" else 2) and not (
            c["data"] or c["unknown"]
        ):
            scores[name] = c["empty"]
    winners = [n for n, v in scores.items() if v and v == max(scores.values())]
    return winners[0] if len(winners) == 1 else None


def collect(raw, frozen, rows):
    history = follow.seal.messages(raw)
    indexed = follow.requests(history, rows)
    calls = follow.tool_coach._arrivals(history, latest_only=False)
    logs = defaultdict(list)
    last = sum(m["role"] == "assistant" for m in history)
    for pos, req, _ in calls:
        name = prev.target(req)
        if name:
            lookup = indexed[pos["issued"]]
            require(lookup.visible <= last and lookup.turn + 1 == lookup.visible)
            logs[name].append({**pos, "state": lookup.state})
    choices = {k: pick(logs, k) for k in POLICIES}
    alerts = {indexed[i].turn for i in frozen["explicit"]}
    require(len(alerts) <= 1)
    # This is post-hoc evidence availability only. The answer cannot be an input to pick.
    metrics = defaultdict(list)
    pages = cfs_citations._pages(raw, trajectory.review(raw))
    require(
        pages
        and len({p["issued"] for _, _, p in pages})
        == sum(q["function"]["name"] == "boutique_pod_metrics" for _, q, _ in calls)
    )
    for row, _, pos in pages:
        if row["periods"] and row["periods"] > 0:
            require(
                0 <= row["throttled_periods"] <= row["periods"]
                and pos["visible_from"] <= last
            )
            metrics[row["service"]].append((pos["visible_from"], pos["issued"]))
    return {
        "last": last,
        "turn": next(iter(alerts), None),
        "logs": dict(logs),
        "metrics": dict(metrics),
        "picks": choices,
    }


def first_stage(visible, turn):
    if visible is None:
        return "none"
    if turn is None:
        return "seen"
    if visible <= turn:
        return "before"
    return "batch" if visible == turn + 1 else "later"


def exposure(record, name):
    entries = record["logs"].get(name, [])
    metric = min(record["metrics"].get(name, []), default=None)
    pages = [(e["visible_from"], e["issued"]) for e in entries if e["state"] == "data"]
    first = min(pages, default=None)
    return {
        "counts": dict(sorted(Counter(r["state"] for r in entries).items())),
        "first_read": min((e["turn"] for e in entries), default=None),
        "data": list(first) if first else None,
        "metric": list(metric) if metric else None,
        "log_when": first_stage(first[0] if first else None, record["turn"]),
        "metric_when": first_stage(metric[0] if metric else None, record["turn"]),
    }


def score(record, groups, grade):
    missed = groups["location"] | groups["mechanism"]
    require(not missed & groups["correct"])
    known = set(record["logs"])
    rows = [
        {"issue": k, **exposure(record, n)}
        for k in ("location", "mechanism", "correct")
        for n in sorted(groups[k])
    ]
    return {
        "last": record["last"],
        "trigger": record["turn"],
        "exact": grade["exact"],
        "passed": grade["issue"] == "pass",
        "pool": len(known),
        "missed_in_pool": len(known & missed),
        "targets": rows,
        "actions": {
            k: "skip" if not choice else "missed" if choice in missed else "other"
            for k, choice in record["picks"].items()
        },
    }


def audit_action(cases, key):
    chosen = {n: r for n, r in cases.items() if r["actions"][key] != "skip"}
    return {
        "picked": len(chosen),
        "missed_target": sum(r["actions"][key] == "missed" for r in chosen.values()),
        "questions": sorted(
            {
                n.split("-")[0]
                for n, r in chosen.items()
                if r["actions"][key] == "missed"
            }
        ),
        "passed": sum(r["passed"] for r in chosen.values()),
        "expected": str(
            sum(Fraction(r["missed_in_pool"], r["pool"]) for r in chosen.values())
        ),
    }


def summarize(rows):
    return {
        "targets": len(rows),
        "logs": dict(sorted(Counter(x["log_when"] for x in rows).items())),
        "metrics": dict(sorted(Counter(x["metric_when"] for x in rows).items())),
        "unknown_only": sum(
            bool(x["counts"].get("unknown")) and not x["data"] for x in rows
        ),
        "no_read": sum(not x["counts"] for x in rows),
        "only_empty": sum(set(x["counts"]) == {"empty"} for x in rows),
    }


def recover():
    staged = {}
    frozen = prev.preflight_priority.verified()
    for g, items in prev.preflight_priority.inputs():
        linked = {}
        for n, raw in items:
            linked[n] = follow.receipt.audit(
                follow.seal.messages(raw), raw["tool_calls"]
            )
            staged[n] = collect(raw, frozen[g][n], linked[n])
        require(h.digest(linked) == follow.cohorts.verified()[g]["digest"])
    # Only after all selections are final, open the original grading records.
    original = prev.verified()["cases"]
    require(
        h.digest(prev.recover()) == prev.DIGEST and original.keys() == staged.keys()
    )
    results = {}
    for group in frozen:
        grading = prev.grades.grading
        rows, key = grading.load(
            grading.REPO / "results" / "grading" / ("v4-" + group) / "grades_final.json"
        )
        for code, row in rows.items():
            case = grading.question(code)
            n = f"{case}-r{key[code]['repeat']}"
            require(n not in results)
            results[n] = score(staged[n], prev.answer(case, row), original[n])
    require(results.keys() == original.keys())
    primary = [
        t
        for r in results.values()
        if r["exact"]
        for t in r["targets"]
        if t["issue"] != "correct"
    ]
    control = [
        t for r in results.values() for t in r["targets"] if t["issue"] == "correct"
    ]
    return {
        "reference": prev.DIGEST,
        "focus": summarize(primary),
        "correct": summarize(control),
        "actions": {k: audit_action(results, k) for k in POLICIES},
        "cases": dict(sorted(results.items())),
    }


def verified():
    result = h.get(DOC)
    require(h.digest(result) == DIGEST and result["reference"] == prev.DIGEST)
    return result


if __name__ == "__main__":
    require(h.digest(recover()) == DIGEST)
    print(verified()["actions"])
