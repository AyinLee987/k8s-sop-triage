"""R308. Can the target of a rejected read be used to choose a service to reinvestigate?"""

from __future__ import annotations

import json
import math
from collections import Counter
from fractions import Fraction

from scripts import harness_session as h
from scripts import history_regrade, preflight_priority
from scripts import priority_outcomes as grades
from triage import boutique, grading, holmes_io, log_stages
from triage.redecision import require

DOC = grades.grading.REPO / "docs" / "PRIORITY_TARGET.json"
DIGEST = "37a491751971666d6bb049b2148cd9fee7a96d81c196b3f4b7f955e29d030a5a"


def target(req):
    fn = req["function"]
    if fn["name"] != "fetch_pod_logs":
        return None
    try:
        args = holmes_io.parse_object(fn["arguments"])
    except json.JSONDecodeError:
        args = grades.follow.params(req, "unparsed")
    except ValueError:
        return None
    if not args:
        return None
    return log_stages._request_service(log_stages.log_parameters(args))


def choose(history, ids):
    if not ids:
        return [], []
    pending = set(ids)
    require(len(pending) == len(ids))
    seen = {}
    selected = {}
    n = 0
    for msg in history:
        if msg["role"] != "assistant":
            continue
        current = set()
        for req in msg.get("tool_calls") or ():
            n += 1
            service = target(req)
            if service:
                seen[service] = None
            if n in pending:
                current.add(n)
                if service:
                    selected[service] = None
        if current:
            require(current == pending)
            return list(seen), list(selected)
    raise ValueError("no matching draft")


def answer(case, row):
    refs = history_regrade._truth(case)
    truth = {f"{case}#{i}": ref for i, ref in enumerate(refs, 1)}
    require(
        len(row["causes"]) == len(truth)
        and {x["cause"] for x in row["causes"]} == truth.keys()
    )
    flags = {"cause_decidable": {k: r["decidable"] for k, r in truth.items()}}
    groups = {"correct": set(), "location": set(), "mechanism": set()}
    for x in row["causes"]:
        service = truth[x["cause"]]["object"]["name"]
        require(service in boutique.SERVICES)
        correct = grading.cause_credit(x, flags)
        require(type(correct) is bool)
        key = (
            "correct"
            if correct
            else "location"
            if x["location"] != "对"
            else "mechanism"
        )
        groups[key].add(service)
    wrong = groups["location"] | groups["mechanism"]
    require(row["pass"] == (not wrong and row["extra_count"] == 0))
    return groups


def chance(n, positive, take):
    require(0 <= positive <= n and 0 <= take <= n)
    return 1 - Fraction(math.comb(n - positive, take), math.comb(n, take))


def evaluate(pool, selection, groups, original):
    require(
        len(set(pool)) == len(pool)
        and len(set(selection)) == len(selection)
        and set(selection) <= set(pool)
    )
    missed = groups["location"] | groups["mechanism"]
    s = set(selection)
    first = set(pool[: len(s)])
    total = chance(len(pool), len(set(pool) & missed), len(s))
    issue = (
        "location"
        if groups["location"]
        else "mechanism"
        if groups["mechanism"]
        else "extra_only"
        if not original["pass"]
        else "pass"
    )
    return {
        "exact": original["exact"],
        "alert": original["broad"] != "no_alert",
        "issue": issue,
        "pool": len(pool),
        "selected": len(s),
        "right_target": bool(s & groups["correct"]),
        "location": bool(s & groups["location"]),
        "mechanism": bool(s & groups["mechanism"]),
        "missed": bool(s & missed),
        "in_pool": bool(set(pool) & missed),
        "first": bool(first & missed),
        "chance": [total.numerator, total.denominator],
    }


def summarize(rows):
    return {
        "n": len(rows),
        "issues": dict(sorted(Counter(x["issue"] for x in rows.values()).items())),
        "mappable": sum(bool(x["selected"]) for x in rows.values()),
        "locations": sum(x["location"] for x in rows.values()),
        "mechanisms": sum(x["mechanism"] for x in rows.values()),
        "already_correct_only": sum(
            x["right_target"] and not x["missed"] for x in rows.values()
        ),
        "matched": sum(x["missed"] for x in rows.values()),
        "questions": sorted({k.split("-")[0] for k, r in rows.items() if r["missed"]}),
        "in_pool": sum(x["in_pool"] for x in rows.values()),
        "first": sum(x["first"] for x in rows.values()),
        "expected": str(sum(Fraction(*x["chance"]) for x in rows.values())),
    }


def recover():
    frozen = preflight_priority.verified()
    choices = {
        g: {
            name: choose(grades.follow.seal.messages(raw), frozen[g][name]["explicit"])
            for name, raw in items
        }
        for g, items in preflight_priority.inputs()
    }
    original = grades.verified()
    require(h.digest(grades.recover()) == grades.DIGEST)
    results = {}
    for g, group in choices.items():
        rows, key = grades.grading.load(
            grades.grading.REPO
            / "results"
            / "grading"
            / ("v4-" + g)
            / "grades_final.json"
        )
        require(group.keys() == original[g]["cases"].keys())
        for code, row in rows.items():
            case = grades.grading.question(code)
            name = f"{case}-r{key[code]['repeat']}"
            require(
                name not in results
                and row["pass"] == original[g]["cases"][name]["pass"]
            )
            results[name] = evaluate(
                *group[name], answer(case, row), original[g]["cases"][name]
            )
    require(len(results) == 42)
    focus = {k: x for k, x in results.items() if x["exact"] and x["issue"] != "pass"}
    return {
        "reference": grades.DIGEST,
        "primary": summarize(focus),
        "without_fv01": summarize(
            {k: x for k, x in focus.items() if not k.startswith("FV01-")}
        ),
        "other_alerts": summarize(
            {k: x for k, x in results.items() if k not in focus and x["alert"]}
        ),
        "silent": summarize({k: x for k, x in results.items() if not x["alert"]}),
        "cases": dict(sorted(results.items())),
    }


def verified():
    result = h.get(DOC)
    require(h.digest(result) == DIGEST and result["reference"] == grades.DIGEST)
    return result


if __name__ == "__main__":
    require(h.digest(recover()) == DIGEST)
    print(verified()["primary"])
