"""R326. Score each delivered report once, keeping disagreement and reuse explicit."""

from collections import Counter
from random import Random

from scripts import joint_handoff as run
from scripts import priority_review_score as prior
from scripts import second_handoff as baseline

src, h, need = run.src, run.h, run.need
DOC = src.DOC.with_name("JOINT_HANDOFF.json")
DIGEST = "b402c98062bf136dd11531c76f8ad96dd894aa2b2b3da6cf4a1c5510d5ea9cee"
SOURCES = [src.DIGEST, prior.DIGEST, baseline.history.DIGEST]


def shipping(labels):
    if labels is None:
        return "unknown"
    if any("shippingservice" in names for names, _, _ in labels):
        return "yes"
    if any(not names for names, _, _ in labels):
        return "unknown"
    return "no"


def lift(row, roots, marks):
    comments = marks["checks"] if marks else []
    return {
        "status": row["success"],
        "extra": row["extras"],
        "causes": row["causes"],
        "shipping": shipping(roots),
        "refs": sorted({r for c in comments for r in (c["refs"] or [])}),
        "lines": sorted({c["line"] for c in comments if c["line"]}),
    }


def index(data, lock):
    revisions = data["revisions"]
    need(lock["jobs"].keys() == revisions.keys())
    for record in [*revisions.values(), *data["grades"].values()]:
        need(bool(record["issue"]) == (record["marks"] is None))
        usage = record["usage"]
        if usage:
            need(
                len(usage) == 3
                and all(type(x) is int and x >= 0 for x in usage)
                and usage[0] >= usage[2]
            )
    proposals = {tuple(job): revisions[j]["marks"] for j, job in lock["jobs"].items()}
    need(len(proposals) == len(revisions))
    available = sorted(k for k, v in proposals.items() if v is not None)
    labels = {tuple(x["job"]): x["roots"] for x in data["labels"]}
    need(
        len(available) == len(data["labels"]) == len(labels)
        and sorted(labels) == available
    )
    shuffle = Random(run.SEED + 1)
    jobs = run.old.layout.numbered(
        [[*job, i] for i in (1, 2) for job in shuffle.sample(available, len(available))]
    )
    need(data["jobs"] == jobs and jobs.keys() == data["grades"].keys())
    seal = data["seal"]
    need(
        seal["shape"] == h.digest(run.old.judge.SHAPE)
        and seal["model"] == h.EDITOR
        and seal["effort"] == "high"
    )
    votes = {tuple(job): data["grades"][j]["marks"] for j, job in jobs.items()}
    return proposals, labels, votes


def organize(lock, data):
    original = prior.verified()["cases"]
    _, old_labels = baseline.read()
    proposals, labels, votes = index(data, lock)
    results = {}
    for case, arms in lock["mapping"].items():
        orig = original[case]["O"]
        results[case] = {
            "O": {
                "source": "O",
                "copies": [lift(orig, old_labels[case, "O", 1], None)],
                "aggregate": orig,
            }
        }
        for arm, source in arms.items():
            keys = [(case, source, i) for i in (1, 2)]
            pairs = [[votes.get((*k, r)) for r in (1, 2)] for k in keys]
            a = prior.paired_verdicts(case, pairs, copies=2)
            samples = [
                lift(
                    prior.paired_verdicts(case, [pair], copies=1),
                    labels.get(k),
                    proposals[k],
                )
                for k, pair in zip(keys, pairs, strict=True)
            ]
            need(a["reports"] == [r["status"] for r in samples])
            results[case][arm] = {"source": source, "copies": samples, "aggregate": a}
    return results


def compare(group, before):
    pairs = {
        case: {a: item[a]["aggregate"] for a in (before, "J")}
        for case, item in group.items()
    }
    changes = prior.transitions(pairs, before, "J")
    extra = []
    unresolved = []
    for case, d in pairs.items():
        first, second = (d[arm]["extras"] for arm in (before, "J"))
        if None in first or None in second:
            unresolved.append(case)
        elif max(second) > min(first):
            extra.append(case)
    changes.update({"possible_more_extra": extra, "unknown_extra": unresolved})
    return changes


def per_copy(group, before):
    """Pair by generation number to surface regressions hidden by a mixed group."""
    events = []
    for case, d in group.items():
        for n, row in enumerate(d["J"]["copies"]):
            base = d[before]["copies"][n if before == "N" else 0]
            lost = [
                i
                for i, (a, b) in enumerate(
                    zip(base["causes"], row["causes"], strict=True), 1
                )
                if a["credit"] == "yes" and b["credit"] != "yes"
            ]
            whole = base["status"] == "yes" and row["status"] != "yes"
            if None in base["extra"] or None in row["extra"]:
                extra = None
            else:
                extra = max(row["extra"]) > min(base["extra"])
            if lost or whole or extra is not False:
                events.append(
                    {
                        "case": case,
                        "copy": n + 1,
                        "lost": lost,
                        "whole": whole,
                        "possible_extra": extra,
                    }
                )
    return events


def jointly_correct(row):
    return (
        row["status"] == "yes"
        and row["shipping"] == "no"
        and row["extra"] == [0, 0]
        and len(row["causes"]) == 2
        and all(x["credit"] == "yes" for x in row["causes"])
    )


def checks(data):
    drafts = [r["marks"] for r in data["revisions"].values() if r["marks"] is not None]
    items = [item for r in drafts for item in r["checks"]]
    return {
        "drafts": len(drafts),
        "without_checks": sum(not d["checks"] for d in drafts),
        "items": len(items),
        "quote": dict(sorted(Counter(i["quote"] for i in items).items())),
        "invalid_reference_lists": sum(i["refs"] is None for i in items),
        "missing_reason": sum(not i["reason"] for i in items),
        "citations": dict(
            sorted(Counter(r for i in items for r in i["refs"] or []).items())
        ),
    }


def analysis(results):
    focus = results[src.PRIMARY]
    summary = {}
    for arm, entry in focus.items():
        samples = entry["copies"]
        summary[arm] = {
            "joint": [jointly_correct(x) for x in samples],
            "cpu": [x["causes"][0]["credit"] for x in samples],
            "network": [x["causes"][1]["credit"] for x in samples],
            "shipping": [x["shipping"] for x in samples],
            "extra": [x["extra"] for x in samples],
            "refs": [x["refs"] for x in samples],
            "whole": entry["aggregate"]["success"],
        }
    reused = sorted(k for k, g in results.items() if g["J"]["source"] == "N")
    controls = {
        k: g for k, g in results.items() if k != src.PRIMARY and k not in reused
    }
    differences = {a: compare(controls, a) for a in ("O", "N")}
    harms = any(
        any(
            row[k]
            for k in (
                "no_longer_stable",
                "lost_causes",
                "uncertain_causes",
                "possible_more_extra",
                "unknown_extra",
            )
        )
        for row in differences.values()
    )
    all_controls = {k: g for k, g in results.items() if k != src.PRIMARY}
    by_copy = {arm: per_copy(all_controls, arm) for arm in ("O", "N")}
    harms = harms or any(by_copy.values())
    missing = any(g[a]["aggregate"]["missing"] for g in results.values() for a in g)
    potential = all(summary["J"]["joint"]) and all(
        not all(summary[m]["joint"]) for m in ("N", "Q", "E")
    )
    return {
        "primary": summary,
        "reused": reused,
        "controls": list(controls),
        "differences": differences,
        "all_controls": {arm: compare(all_controls, arm) for arm in ("O", "N")},
        "copy_warnings": by_copy,
        "missing": missing,
        "harm_or_unknown": harms,
        "eligible_for_manual_confirmation": potential and not missing and not harms,
    }


def score(data):
    lock = run.checked()
    results = organize(lock, data)
    return {
        "cases": results,
        "assessment": analysis(results),
        "checks": checks(data),
        "usage": {s: prior.costs(data[s]) for s in ("revisions", "grades")},
    }


def recover(root):
    data = run.eval_all(root)
    return {"sources": SOURCES, "data": data, "score": score(data)}


def verified():
    obj = h.get(DOC)
    need(
        h.digest(obj) == DIGEST
        and obj["sources"] == SOURCES
        and obj["score"] == score(obj["data"])
    )
    return obj["score"]


if __name__ == "__main__":
    values = verified()
    print(h.encode(values["assessment"]))
    print(h.encode(values["usage"]))
