"""R289. Separate coverage of an explicit contradiction from the effect of an accepted edit."""

from __future__ import annotations

from collections import Counter
from itertools import product

from scripts import grade_coverage as cover
from scripts import handoff_incident_weight as old
from scripts import report_window_zero as q
from scripts import symptom_self_review as reports

h, need = q.h, q.need
DOC = old.DOC.with_name("REPORT_WINDOW_ZERO.json")
DIGEST = "d595502dc0e76566e82a92e4b07b6776d2ee4a619bee72606cbce0106cfdbb34"
TRIALS = ("original", "format", "annex")


def legacy(rows, source):
    need(
        len(source) == 84
        and {k for k, x in source.items() if x["eligible"]} == set(rows)
    )
    need(
        all(
            [str(i) for i in source[k]["eligible"]] == list(r["items"])
            for k, r in rows.items()
        )
    )
    result = {}
    for arm in q.ARMS:
        saved = []
        lost = []
        affected = set()
        outcomes = Counter()
        tags = Counter()
        alarm = []
        for k, x in source.items():
            moves = q.moves(rows[k], arm) if k in rows else []
            marks = x["versions"][",".join(map(str, moves))]
            before = x["versions"][""]["single"]
            outcomes.update({m: int(v) for m, v in marks.items()})
            if marks["single"] != before:
                (lost if before else saved).append(k)
            if moves:
                affected.add(x["case"])
                alarm.append(k)
                tags.update(x["truth"][str(i)] for i in moves)
        result[arm] = {
            "scores": dict(outcomes),
            "reports": len(alarm),
            "cases": sorted(affected),
            "hits": [tags[k] for k in (True, False, None)],
            "gained": saved,
            "lost": lost,
        }
    return result


def live(rows):
    expected = {
        (k, a, i)
        for k in q.v.CASES
        for a in ("original", *q.v.ARMS)
        for i in ((1,) if a == "original" else (1, 2))
    }
    need(len(rows) == len(expected) and {tuple(r["key"]) for r in rows} == expected)
    for r in rows:
        k = r["key"][0]
        need(list(r["items"]) == (["2"] if k in ("FL01", "FL04") else []))
    return {
        arm: {
            k: sum(bool(q.moves(r, arm)) for r in rows if r["key"][0] == k)
            for k in q.v.CASES
        }
        for arm in q.ARMS
    }


def votes(rows, records):
    required = {tuple(r["key"]) for r in rows if q.moves(r, "C")}
    out = {}
    for record in records:
        key = tuple(record["key"])
        need(key not in out and key in required)
        cells = {}
        for variant in TRIALS:
            pair = record["marks"][variant]
            need(len(pair) == 2)
            for mark in pair:
                if mark is not None:
                    q.previous.score._validate(key[0], mark)
            complete = all(m is not None for m in pair)
            passed = complete and all(m["success"] for m in pair)
            cells[variant] = {
                "v4": passed,
                "strict": complete and all(m["strict"] for m in pair),
                "listed": record["listed"][variant],
                "paired": passed and record["listed"][variant],
                "all_fail": complete and all(not m["success"] for m in pair),
                "missing": sum(m is None for m in pair),
            }
        out[key] = cells
    need(set(out) == required)
    summary = {
        variant: {
            field: sum(c[variant][field] for c in out.values())
            for field in ("v4", "strict", "listed", "paired", "all_fail", "missing")
        }
        for variant in TRIALS
    }
    summary["new_vs_both"] = sum(
        c["original"]["all_fail"] and c["format"]["all_fail"] and c["annex"]["paired"]
        for c in out.values()
    )
    summary["lost_vs_either"] = sum(
        (c["original"]["paired"] or c["format"]["paired"]) and not c["annex"]["paired"]
        for c in out.values()
    )
    return summary


def compare(papers, jobs, results):
    targets = {k: m for k, p in papers.items() if (m := q.treatment(p))}
    need(jobs.keys() == results.keys())
    need(all(bool(r["issue"]) == (r["marks"] is None) for r in results.values()))
    index = {tuple(task): results[j]["marks"] for j, task in jobs.items()}
    need(
        len(index) == len(jobs)
        and set(index) == {(*k, t, r) for k, t, r in product(targets, TRIALS, (1, 2))}
    )
    out = []
    for key, drafts in sorted(targets.items()):
        names = [t["object"]["name"] for t in q.v.grade._truth(key[0])]

        def listed(answer, names=names):
            row = cover.coverage(answer, names)
            return row["status"] == "complete" and row["single"] == len(names)

        out.append(
            {
                "key": list(key),
                "listed": {a: listed(drafts[a]) for a in TRIALS},
                "marks": {a: [index[(*key, a, r)] for r in (1, 2)] for a in TRIALS},
            }
        )
    return out


def summary(data, source):
    return {
        "legacy": legacy(data["legacy"], source),
        "live": live(data["live"]),
        "treatment": votes(data["live"], data["graded"]),
    }


def recover(root):
    jobs, results = q.execute(root)
    papers = q.recent(root)
    locked = q.previous.check()
    for key, p in papers.items():
        (claims,) = [r["roots"] for r in locked["claims"] if tuple(r["task"]) == key]
        need(claims == q.previous.labels(p["answer"]))
        if key[0] == "FL01":
            need(claims[1] == [["adservice"], "secondary", "network"])
        if key[0] == "FL04":
            need(claims[1] == [["frontend"], "secondary", "cpu"])
    source = old.source()
    need(
        h.digest(source) == h.get(old.DOC)["input_sha"]
        and h.digest(h.get(old.DOC)) == old.DIGEST
    )
    data = {
        "legacy": {k: q.inspect(p) for k, p in sorted(reports.sources(root).items())},
        "live": [{"key": list(k), **q.inspect(p)} for k, p in sorted(papers.items())],
        "graded": compare(papers, jobs, results),
        "issues": dict(Counter(r["issue"] for r in results.values())),
        "costs": q.previous.usage.costs(root / "window289", results),
    }
    data["summary"] = summary(data, source)
    return data


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and summary(data, old.source()) == data["summary"])
    return data


if __name__ == "__main__":
    print(h.encode(check()["summary"]))
