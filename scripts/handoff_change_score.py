"""R315. Evaluate frozen alerts at the same level as their target, with paired votes."""

from collections import Counter, defaultdict
from fractions import Fraction

from scripts import handoff_changes as change

h, need = change.h, change.need
DOC = change.DOC.with_name("HANDOFF_CHANGE_SCORE.json")
DIGEST = "91f0b4aaa686f848742fa5e7d150a4d1d311a5ff3b6f4b559a7b88dd61e66c92"
AXES = ("position", "mechanism", "credit")


def verdicts():
    records = change.releases()
    output = {}
    for r, jobfield, votefield in (
        ("287", "grade_jobs", "grade"),
        ("311", "judge_jobs", "grades"),
        ("313", "jobs", "grades"),
    ):
        source = records[r]
        jobs = source[jobfield]
        votes = source[votefield]
        need(votes.keys() == jobs.keys())
        pairs = {key: [None, None] for key in change.roster(r)}
        check = set()
        for j, (k, a, i, rep) in jobs.items():
            key = (k, "original" if r == "311" and a == "O" else a, i)
            need(key in pairs and rep in (1, 2) and (key, rep) not in check)
            check.add((key, rep))
            row = votes[j]
            need(bool(row["issue"]) == (row["marks"] is None))
            pairs[key][rep - 1] = row["marks"]
        need(len(jobs) == len(pairs) * 2)
        for key, pair in pairs.items():
            output[r, *key] = change.holmes.paired_verdicts(key[0], [pair], copies=1)
    return output


def transition(x, y):
    if "missing" in (x, y):
        return "missing"
    if "split" in (x, y):
        return "split"
    if x == y:
        return "kept" if x == "yes" else "absent"
    return "loss" if x == "yes" else "gain"


def extra(row):
    vals = row["extras"]
    if None in vals:
        return "missing"
    return "yes" if min(vals) > 0 else "no" if max(vals) == 0 else "split"


def inspect(row, before, after, truth):
    need(len(truth) == len(before["causes"]) == len(after["causes"]))
    items = row.get("items", [])
    aliases = set()
    causes = []
    links = {}
    for i, target in enumerate(truth):
        accepted = {target["object"]["name"], *target.get("accept_objects", [])}
        mechanism = target["mechanism"]
        names = {(service, mechanism) for service in accepted}
        need(not aliases & names)
        aliases.update(names)
        candidates = [
            j
            for j, item in enumerate(items)
            if (item["service"], item["kind"]) in names
        ]
        need(len(candidates) <= 1)
        if candidates:
            links[candidates[0]] = i
        stages = {
            metric: transition(before["causes"][i][metric], after["causes"][i][metric])
            for metric in AXES
        }
        causes.append({**stages, "decidable": target["decidable"]})
    loss = {i for i, c in enumerate(causes) if c["credit"] == "loss"}
    alerts = []
    for j, item in enumerate(items):
        if item["state"] == "kept":
            continue
        index = links.get(j)
        alerts.append(
            {
                "item": j + 1,
                "cause": index + 1 if index is not None else None,
                "change": item["state"],
                "result": "unmatched" if index is None else causes[index]["credit"],
            }
        )
    return {
        "job": row["job"],
        "skip": row["skip"],
        "changed": row.get("changed", False),
        "role_only": row.get("role_only", False),
        "before": before["success"],
        "after": after["success"],
        "whole": transition(before["success"], after["success"]),
        "extra": transition(extra(before), extra(after)),
        "causes": causes,
        "alerts": alerts,
        "pool": len(items),
        "reachable": len(loss & set(links.values())),
    }


def hist(values):
    return dict(sorted(Counter(values).items()))


def within_origin(rows):
    """Draw the same number of item checks separately within each original."""
    groups = defaultdict(list)
    for r in rows:
        groups[tuple(r["job"][:2])].append(r)
    expected = Fraction()
    for part in groups.values():
        n = sum(r["pool"] for r in part)
        alerts = sum(len(r["alerts"]) for r in part)
        hits = sum(r["reachable"] for r in part)
        need(0 <= alerts <= n and 0 <= hits <= n)
        if n:
            expected += Fraction(alerts * hits, n)
    return expected


def summary(rows):
    alerts = [x for r in rows for x in r["alerts"]]
    hits = [x for x in alerts if x["result"] == "loss"]
    cases = sorted(
        {
            r["job"][1][:4]
            for r in rows
            if any(a["result"] == "loss" for a in r["alerts"])
        }
    )
    originals = {tuple(r["job"][:2]): r["before"] for r in rows}

    def opening(reports):
        return {
            "opened": len(reports),
            "with_any_loss": sum(
                any(c["credit"] == "loss" for c in r["causes"]) for r in reports
            ),
            "worse": sum(r["whole"] == "loss" for r in reports),
            "better": sum(r["whole"] == "gain" for r in reports),
        }

    def losses(reports):
        return sum(c["credit"] == "loss" for r in reports for c in r["causes"])

    return {
        "totals": opening(rows),
        "skipped": hist(r["skip"] for r in rows if r["skip"]),
        "whole": hist(r["whole"] for r in rows),
        "original_once": hist(originals.values()),
        "before": hist(r["before"] for r in rows),
        "after": hist(r["after"] for r in rows),
        "extra": hist(
            {"gain": "introduced", "loss": "removed"}.get(r["extra"], r["extra"])
            for r in rows
        ),
        "targets": {
            metric: hist(c[metric] for r in rows for c in r["causes"])
            for metric in AXES
        },
        "may_abstain": hist(
            c["credit"] for r in rows for c in r["causes"] if not c["decidable"]
        ),
        "any_change": opening([r for r in rows if r["changed"]]),
        "role_only": sum(r["role_only"] for r in rows),
        "warned": opening([r for r in rows if r["alerts"]]),
        "reports_with_match": sum(
            any(a["result"] == "loss" for a in r["alerts"]) for r in rows
        ),
        "pool": sum(r["pool"] for r in rows),
        "alerts": len(alerts),
        "outcomes": hist(a["result"] for a in alerts),
        "by_change": {
            s: hist(a["result"] for a in alerts if a["change"] == s)
            for s in ("removed", "unknown", "different")
        },
        "hits": len(hits),
        "hit_cases": cases,
        "lost": losses(rows),
        "missed": losses(rows) - len(hits),
        "skipped_losses": losses([r for r in rows if r["skip"]]),
        "reachable": sum(r["reachable"] for r in rows),
        "random_mean": str(within_origin(rows)),
    }


def gate(total):
    return (
        len(total["hit_cases"]) >= 2
        and 2 * total["hits"] >= total["alerts"]
        and 2 * total["hits"] >= total["lost"]
        and total["hits"] > Fraction(total["random_mean"])
    )


def score():
    changes = change.checked()
    votes = verdicts()
    rows = []
    for r in changes:
        release, k, a, i = r["job"]
        truth = change.source.q.grade._truth(k[:4])
        rows.append(
            inspect(r, votes[release, k, "original", 1], votes[release, k, a, i], truth)
        )
    groups = defaultdict(list)
    for row in rows:
        groups["/".join(row["job"][:2])].append(row)
    total = summary(rows)
    return {
        "input": change.DIGEST,
        "all": total,
        "advance": gate(total),
        "sources": {
            s: summary([r for r in rows if r["job"][0] == s]) for s in change.SOURCES
        },
        "originals": {s: summary(group) for s, group in sorted(groups.items())},
        "pairs": rows,
    }


def by_case(rows):
    grouped = defaultdict(list)
    for row in rows:
        grouped[row["job"][1][:4]].append(row)
    return {k: summary(part) for k, part in sorted(grouped.items())}


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and score() == data)
    return data


if __name__ == "__main__":
    report = verified()
    print(report["all"])
    for name, v in by_case(report["pairs"]).items():
        print(name, v["alerts"], v["hits"], v["lost"], v["random_mean"])
