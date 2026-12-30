"""R307. Original V4 verdicts for archived alerts. The verdicts are never inputs to replay."""

from __future__ import annotations

from collections import Counter

from scripts import compare_grades as grading
from scripts import harness_session as h
from scripts import preflight_priority as priority
from scripts import priority_recovery as follow
from triage.redecision import require

DOC = grading.REPO / "docs" / "PRIORITY_OUTCOMES.json"
DIGEST = "a66dcd2f2529216508a1a081560ec5ba1756736d19c46eaf01c66d47618aa3b1"


def bound(packet, code, answer):
    start = f"<<<回答开始 {code}>>>"
    stop = f"<<<回答结束 {code}>>>"
    return (
        packet.count(start) == packet.count(stop) == 1
        and start + "\n" + answer.strip() + "\n" + stop in packet
    )


def original(group, items):
    folder = grading.REPO / "results" / "grading" / ("v4-" + group)
    grades, key = grading.load(folder / "grades_final.json")
    batches = grading.checked_batches(key)
    packet = (folder / "gemini_prompt.md").read_text(encoding="utf8")
    expected = (
        {k: {*v} for k, v in follow.seal.pilots.PILOTS.items()}
        if group == "pilot"
        else {"v4-learn-S0": {n.split("-")[0] for n in items}}
    )
    require(batches.keys() == expected.keys() and grades.keys() == key.keys())
    records = {}
    for code, r in grades.items():
        link = key[code]
        tag = link["tag"]
        q = grading.question(code)
        rep = f"r{link['repeat']}"
        ident = q + "-" + rep
        require(
            q in expected[tag] and code in batches[tag].rows and ident not in records
        )
        require(
            r["id"] == f"{tag} {q} {rep}"
            and bound(packet, code, items[ident]["result"])
        )
        require(type(r["pass"]) is bool and type(r["strict_pass"]) is bool)
        records[ident] = {"pass": r["pass"], "strict": r["strict_pass"]}
    require(records.keys() == items.keys())
    return records


def tally(group):
    return {
        "n": len(group),
        "questions": len({k.split("-")[0] for k in group}),
        "pass": sum(r["pass"] for r in group.values()),
        "strict": sum(r["strict"] for r in group.values()),
    }


def slices(joined):
    exact = {n: r for n, r in joined.items() if r["exact"]}
    return {
        "all": tally(joined),
        "no_alert": tally(
            {n: r for n, r in joined.items() if r["broad"] == "no_alert"}
        ),
        "any_alert": tally(
            {n: r for n, r in joined.items() if r["broad"] != "no_alert"}
        ),
        "exact": tally(exact),
        **{
            k: {
                part: tally({n: r for n, r in exact.items() if r[k] == part})
                for part in ("none", "some", "all")
            }
            for k in ("broad", "narrow", "next")
        },
        "missed_verdict": tally({n: r for n, r in exact.items() if not r["pass"]}),
    }


def recover():
    frozen = follow.verified()
    cohorts = {}
    profiles = {}
    for group, items in priority.inputs():
        outcomes = original(group, dict(items))
        require(outcomes.keys() == frozen[group].keys())
        joined = {
            n: {
                **outcomes[n],
                **{k: r[k] for k in ("exact", "broad", "narrow", "next")},
            }
            for n, r in frozen[group].items()
        }
        cohorts[group] = {"counts": slices(joined), "cases": joined}
        require(not profiles.keys() & joined.keys())
        profiles.update(joined)
    alerts = [a for g in cohorts for d in frozen[g].values() for a in d["alerts"]]
    active = [
        a
        for g in cohorts
        for d in frozen[g].values()
        if d["exact"]
        for a in d["alerts"]
    ]

    def counts(rows):
        return {
            "alerted": len(rows),
            "unreconstructed": sum(not a["reconstructed"] for a in rows),
            "methods": dict(sorted(Counter(a["method"] for a in rows).items())),
            "any_data": sum(
                any(p["state"] == "data" for p in a["peers"]) for a in rows
            ),
            "specific_data": dict(
                sorted(
                    Counter(
                        a["method"]
                        for a in rows
                        if any(p["state"] == "data" and p["narrow"] for p in a["peers"])
                    ).items()
                )
            ),
            "unchecked_only": sum(
                any(p["state"] == "unknown" for p in a["peers"])
                and not any(p["state"] == "data" for p in a["peers"])
                for a in rows
            ),
        }

    return {
        "alerts": follow.DIGEST,
        **cohorts,
        "combined": slices(profiles),
        "excluding_fv01": slices(
            {n: r for n, r in profiles.items() if not n.startswith("FV01-")}
        ),
        "calls": counts(alerts),
        "exact_calls": counts(active),
    }


def verified():
    result = h.get(DOC)
    require(h.digest(result) == DIGEST and result["alerts"] == follow.DIGEST)
    return result


if __name__ == "__main__":
    result = verified()
    require(h.digest(recover()) == DIGEST)
    print(result["combined"])
