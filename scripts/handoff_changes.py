"""R315. Mark structured cause changes without reading any grading decisions."""

from collections import Counter

from scripts import priority_review_score as holmes
from scripts import selective_probe_score as sol
from scripts import ticket_probe_archive as source

h, need = source.h, source.need
DOC = source.DOC.with_name("HANDOFF_CHANGES.json")
DIGEST = "04d7522359723d387fdc03215de9406c0a097b348c123c967fa57c9b3192ca23"
SOURCES = {"287": source.DIGEST, "311": holmes.DIGEST, "313": sol.DIGEST}


def compare(before, after):
    """Indexes refer to root_causes (one-based). A warning is a request for review."""
    for rows in (before, after):
        if rows is None:
            return {"skip": "missing"}
        for names, role, kind in rows:
            need(set(names) <= source.SERVICES)
            need(role in ("primary", "secondary", None))
            need(kind in (*source.KINDS, None))
            if len(names) != 1:
                return {"skip": "object"}
            if kind is None:
                return {"skip": "mechanism"}

    def keys(rows):
        return Counter((names[0], m, r) for names, r, m in rows)

    def causes(rows):
        return Counter((names[0], m) for names, _, m in rows)

    changed = keys(before) != keys(after)
    candidates = []
    for service, kind in sorted(causes(before)):
        if kind == "unknown":
            continue
        left = [
            i for i, ([s], _, m) in enumerate(before, 1) if (s, m) == (service, kind)
        ]
        right = [i for i, ([s], _, _) in enumerate(after, 1) if s == service]
        kinds = {after[i - 1][2] for i in right}
        result = (
            "kept"
            if kind in kinds
            else "removed"
            if not right
            else "unknown"
            if kinds == {"unknown"}
            else "different"
        )
        candidates.append(
            {
                "service": service,
                "kind": kind,
                "old": left,
                "new": right,
                "state": result,
            }
        )
    return {
        "skip": "",
        "changed": changed,
        "role_only": changed and causes(before) == causes(after),
        "items": candidates,
    }


def releases():
    # Verify each stored file as an opaque object. Only the pre-existing structured
    # labels and original session fingerprints are needed to generate suggestions.
    records = {}
    for r, mod in (("287", source), ("311", holmes), ("313", sol)):
        raw = h.get(mod.DOC)
        need(h.digest(raw) == SOURCES[r])
        records[r] = raw if r == "287" else raw["data"]
    return records


def readable(root):
    data = releases()["311"]
    stage, review, answers = holmes.trial.review(root)
    need(stage.jobs == data["assignments"] and review == data["reviews"])
    need(h.digest(holmes.trial.grades(answers).seal()) == data["grade_digest"])
    return [
        {"job": list(k), "roots": source.labels(answers[k])} for k in sorted(answers)
    ]


def roster(r):
    if r == "311":
        cases = holmes.roster()
        arms = holmes.trial.ARMS
    else:
        need(r in ("287", "313"))
        cases = source.q.CASES if r == "287" else sol.CASES
        arms = source.q.ARMS
    jobs = []
    for k in cases:
        jobs.append((k, "original", 1))
        jobs.extend((k, a, i) for a in arms for i in (1, 2))
    return jobs


def project(inputs):
    traces = releases()
    sources = {
        "287": (traces["287"]["claims"], "task"),
        "311": (inputs, "job"),
        "313": (traces["313"]["reports"], "job"),
    }
    out = []
    for r, (entries, field) in sources.items():
        labels = {}
        for rec in entries:
            k, a, i = rec[field]
            if r == "311" and a == "O":
                a = "original"
            labels[k, a, i] = rec["roots"]
        keys = roster(r)
        need(len(entries) == len(keys) and set(labels) == set(keys))
        for k, a, i in keys:
            if a == "original":
                continue
            out.append(
                {
                    "job": [r, k, a, i],
                    **compare(labels[k, "original", 1], labels[k, a, i]),
                }
            )
    need(len(out) == 126)
    return out


def recover(root):
    inputs = readable(root)
    return {"sources": SOURCES, "roots311": inputs, "changes": project(inputs)}


def checked():
    record = h.get(DOC)
    need(h.digest(record) == DIGEST and record["sources"] == SOURCES)
    need(project(record["roots311"]) == record["changes"])
    return record["changes"]


if __name__ == "__main__":
    print(Counter(row["skip"] or "compared" for row in checked()))
