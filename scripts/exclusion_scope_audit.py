"""R292. Join immutable exclusion spans to the answer key only after reading.

A match names a *candidate* for a scope check. A network denial on one
unrelated connection can share the right service and the right kind.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

from scripts import exclusion_names_audit as names
from scripts import exclusion_reading as q
from scripts import impact_split_score as usage

h, need = q.h, q.need
DOC = Path(__file__).resolve().parents[1] / "docs" / "EXCLUSION_READINGS.json"
DIGEST = "ee1c2a5d114a3d9ff353bf278069793ad9e47a7000f252b5d6a76ff5c2f97d10"


def binding():
    ids, marks = q.v.joint.read(h.get(q.v.joint.DOC))
    labels = {}
    for s in sorted(q.v.j.all_versions()):
        case = ids.get(s, s[:4])
        need(case.startswith(("FL", "FV")))
        targets = q.v.grade._truth(case)
        labels[s] = {
            "case": case,
            "source": "codex" if s in ids else "holmes",
            "targets": {row["object"]["name"]: row["mechanism"] for row in targets},
            "original": [marks[s, (), i] for i in (1, 2)],
        }
        need(len(labels[s]["targets"]) == len(targets))
    return labels


def metadata(papers):
    return {
        s: {
            "turn": p["turn"],
            "length": len(p["text"]),
            "sha": h.digest(p["text"]),
            "list": names.project(p["text"]),
        }
        for s, p in papers.items()
    }


def verify_span(span, n):
    if type(span) is str:
        need(span in ("absent", "multiple", "length"))
        return
    need(type(span) is list and len(span) == 3)
    a, b, sha = span
    need(type(a) is type(b) is int and 0 <= a < b <= n and 5 <= b - a <= 450)
    need(type(sha) is str and re.fullmatch("[0-9a-f]{64}", sha))


def inspect_votes(row, n):
    marks = row["marks"]
    need((marks is None) == bool(row["issue"]))
    if marks is None:
        return Counter({"missing": 1})
    need(type(marks) is list)
    totals = Counter()
    for service, kind, quote, counter in marks:
        need(service in q.SERVICES and kind in q.KINDS)
        verify_span(quote, n)
        totals["items"] += 1
        totals["located" if type(quote) is list else quote] += 1
        if counter is not None:
            verify_span(counter, n)
            totals["counter"] += 1
            if type(counter) is not list:
                totals["bad_counter"] += 1
    return totals


def matching(marks, service, kind):
    if marks is None:
        return None
    return [
        [i, k, src, counter]
        for i, (s, k, src, counter) in enumerate(marks, 1)
        if s == service and k in ("whole", kind)
    ]


def status(votes):
    """Separate missing readings, scope disagreement, retained alternatives and unmatched text."""
    if None in votes:
        return "missing"
    if not any(votes):
        return "none"
    if not all(votes):
        return "single"
    if any(
        type(quote) is not list or (ctr is not None and type(ctr) is not list)
        for group in votes
        for _, _, quote, ctr in group
    ):
        return "unbound"
    if any(ctr is not None for group in votes for _, _, _, ctr in group):
        return "counter"
    first, second = votes
    if not {p[1] for p in first} & {p[1] for p in second}:
        return "scope_split"
    return "paired"


def detail(paper, service, mechanism, pairs):
    votes = [matching(m, service, mechanism) for m in pairs]
    spans = [
        src[:2]
        for group in votes
        if group
        for _, _, src, _ in group
        if type(src) is list
    ]
    same = any(
        ka == kb
        and type(a) is list
        and type(b) is list
        and max(a[0], b[0]) < min(a[1], b[1])
        for _, ka, a, _ in votes[0] or []
        for _, kb, b, _ in votes[1] or []
    )
    return {
        "state": status(votes),
        "votes": [
            [r[0] for r in group] if group is not None else None for group in votes
        ],
        "shared": same,
        "screen": names.match(paper["list"], service, spans),
    }


def report_group(papers, labels, details):
    selected = [details[s][t] for s in papers for t in labels[s]["targets"]]
    totals = names.summary({s: row["list"] for s, row in papers.items()})
    for which, arm in totals["arms"].items():
        arm["with_target"] = sum(bool(d["screen"][which]["rows"]) for d in selected)
        arm["reports_with_target"] = sum(
            any(d["screen"][which]["rows"] for d in details[s].values()) for s in papers
        )
        arm["paired"] = sum(
            d["state"] == "paired" and bool(d["screen"][which]["rows"])
            for d in selected
        )
        arm["paired_overlap"] = sum(
            d["state"] == "paired" and bool(d["screen"][which]["overlap"])
            for d in selected
        )
    totals["targets"] = len(selected)
    totals["states"] = dict(Counter(x["state"] for x in selected))
    totals["shared"] = sum(x["shared"] and x["state"] == "paired" for x in selected)
    return totals


def validate_screen(screen, n):
    need(
        set(screen) == {"status", "roots", "rows"}
        and screen["status"] in ("complete", "malformed", "nonfinal")
    )
    roots = screen["roots"]
    need(
        type(roots) is list
        and len(set(roots)) == len(roots)
        and set(roots) <= set(q.SERVICES)
    )
    need(type(screen["rows"]) is list)
    if screen["status"] != "complete":
        need(not roots and not screen["rows"])
    pos = 0
    for i, r in enumerate(screen["rows"], 1):
        need(set(r) == {"A", "B", "C", "signals", "index", "span"} and r["index"] == i)
        start, end = r["span"]
        need(type(start) is type(end) is int and pos <= start < end <= n)
        pos = end
        need(
            type(r["A"]) is list
            and len(set(r["A"])) == len(r["A"])
            and set(r["A"]) <= set(q.SERVICES)
        )
        need(r["B"] == [x for x in r["A"] if x not in roots])
        sig = r["signals"]
        need(
            len(set(sig)) == len(sig) and set(sig) <= set(names.exclusion_names.SIGNALS)
        )
        need(r["C"] == (r["B"] if len(sig) >= 2 or len(r["A"]) > 1 else []))


def derive(data):
    papers, labels, rows = (data[k] for k in ("papers", "labels", "readings"))
    need(papers.keys() == labels.keys() and labels == binding())
    jobs = q.design(papers)[0]
    need(jobs == data["jobs"] and rows.keys() == jobs.keys())
    counts = Counter()
    votes = {s: [None, None] for s in papers}
    for s, report in papers.items():
        need(set(report) == {"turn", "sha", "length", "list"})
        turn = report["turn"]
        if labels[s]["source"] == "codex":
            need(turn is None)
        else:
            need(type(turn) is int and turn >= 1)
        need(type(report["length"]) is int and report["length"] > 0)
        need(re.fullmatch("[0-9a-f]{64}", report["sha"]))
        validate_screen(report["list"], report["length"])
    for j, (s, r) in jobs.items():
        counts.update(inspect_votes(rows[j], papers[s]["length"]))
        votes[s][r - 1] = rows[j]["marks"]
    details = {
        s: {k: detail(papers[s], k, m, votes[s]) for k, m in row["targets"].items()}
        for s, row in labels.items()
    }
    groups = {
        group: report_group(
            {s: v for s, v in papers.items() if group in ("all", labels[s]["source"])},
            labels,
            details,
        )
        for group in ("all", "codex", "holmes")
    }
    return {"groups": groups, "readings": dict(counts), "details": details}


def recover(root):
    papers, _, rows = q.execute(root)
    data = {
        "labels": binding(),
        "papers": metadata(papers),
        "jobs": q.design(papers)[0],
        "readings": rows,
        "usage": usage.costs(root / "denial292", rows),
    }
    data["summary"] = derive(data)
    return data


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and derive(data) == data["summary"])
    return data


if __name__ == "__main__":
    print(h.encode(check()["summary"]["groups"]))
