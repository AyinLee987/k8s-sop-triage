"""R287. Bind anonymous votes and reviewer references to the released measurements."""

from __future__ import annotations

import re
from pathlib import Path

from scripts import impact_split_score as usage
from scripts import ticket_probe_review as q
from scripts import ticket_probe_score as score
from triage.holmes_io import diagnosis_block

h, need = q.h, q.need
DOC = Path(__file__).resolve().parents[1] / "docs" / "TICKET_PROBE.json"
DIGEST = "8c5da8c0fa849ba59bc125da5449f5f3357509db5145e5fa539b9b14c2268f26"
KINDS = ("cpu", "app", "network", "config", "unknown")
SERVICES = q.audit.probe.SERVICES


def labels(report):
    """Record explicit structured claims. Free text and alternatives still need a separate audit."""
    obj, state = diagnosis_block(report)
    rows = (
        obj.get("root_causes")
        if state == "complete" and isinstance(obj, dict)
        else None
    )
    if not isinstance(rows, list) or not all(type(x) is dict for x in rows):
        return None
    out = []
    for row in rows:
        name = str(row.get("object", "")).lower()
        targets = sorted(
            k
            for k in SERVICES
            if re.search(
                rf"(?<![a-z0-9-]){re.escape(k)}(?:-[a-z0-9]{{8,10}}-[a-z0-9]{{5}})?(?![a-z0-9-])",
                name,
            )
        )
        role = row.get("role")
        kind = row.get("mechanism")
        out.append(
            [
                targets,
                role if role in ("primary", "secondary") else None,
                kind if kind in KINDS else None,
            ]
        )
    return out


def check_rows(rows):
    for r in rows:
        need(
            set(r)
            == {
                "service",
                "container",
                "mode",
                "success",
                "failed",
                "unknown",
                "status",
                "slow",
            }
        )
        need(
            r["service"] in SERVICES
            and r["mode"] in (*q.audit.probe.MODES, "none", "unsupported")
        )
        need(
            q.audit.probe.LABEL.fullmatch(r["container"])
            and re.fullmatch("[a-z_]+", r["status"])
        )
        need((r["slow"] is not None) == (r["status"] == "ok"))
        for field in ("success", "failed", "unknown", "slow"):
            need(r[field] is None or type(r[field]) is int and r[field] >= 0)
        if r["status"] == "ok":
            need(
                0 <= r["slow"] <= r["success"]
                and r["success"] >= 4
                and r["failed"] == r["unknown"] == 0
            )


def projection(paper):
    observed = paper["observed"]
    check_rows(paper["probe"]["rows"])
    totals = [
        sum(u.get(k, 0) for u in observed["usage"])
        for k in ("input_tokens", "output_tokens", "cached_input_tokens")
    ]
    calls = observed["queries"]
    need(set(calls) == {"calls", "failed", "complete", "logs", "filtered", "repeat"})
    need(all(type(v) is int and 0 <= v <= calls["calls"] <= 32 for v in calls.values()))
    need(calls["complete"] + calls["filtered"] + calls["failed"] == calls["calls"])
    return {
        "observed": {
            **{
                k: observed[k]
                for k in ("queries", "elapsed", "passed_to_grader", "timeout")
            },
            "usage": totals,
        },
        "probe": {k: paper["probe"][k] for k in ("offsets", "interval_s", "rows")},
    }


def derive(data):
    cases = data["cases"]
    need(set(cases) == set(q.CASES))
    requested = set()
    delivered = set()
    for k, scene in cases.items():
        names = [(x["service"], x["container"]) for x in scene["probe"]["rows"]]
        need({s for s, _ in names} == SERVICES and names == sorted(set(names)))
        if scene["observed"]["passed_to_grader"]:
            delivered.add((k, "original", 1))
            requested.update((k, a, i) for a in q.ARMS for i in (1, 2))
    jobs = data["review_jobs"]
    need(len(requested) == len(jobs) and requested == {tuple(r) for r in jobs.values()})
    need(jobs.keys() == data["review"].keys())
    for j, task in jobs.items():
        item = data["review"][j]
        mark = item["marks"]
        need(bool(item["issue"]) == (mark is None))
        if mark is None:
            continue
        k, a, _ = task
        refs = mark["refs"]
        have = (
            {f"E{i:02}" for i, _ in enumerate(cases[k]["probe"]["rows"], 1)}
            if a != "A"
            else set()
        )
        need(refs is None or (set(refs) <= have and len(refs) == len(set(refs))))
        delivered.add(tuple(task))
    reported = {tuple(rec["task"]) for rec in data["claims"]}
    need(len(reported) == len(data["claims"]) and reported == delivered)
    need(
        {(*key, r) for key in delivered for r in (1, 2)}
        == {tuple(task) for task in data["grade_jobs"].values()}
    )
    marks = q.grid(data["grade_jobs"], data["grade"])
    return score.summarize(marks)


def recover(root):
    papers = q.audit.complete(root / "isolated287")
    answers, _, reviews = q.review(root)
    marks, _, grades = q.execute(root)
    info = {
        "cases": {k: projection(p) for k, p in papers.items()},
        "review_jobs": q.reviews(papers).jobs,
        "review": reviews,
        "claims": [
            {"task": list(key), "roots": labels(answers[key])}
            for key in sorted(answers)
        ],
        "grade_jobs": q.grades(answers).jobs,
        "grade": grades,
        "usage": {
            "review": usage.costs(root / "review287", reviews),
            "grade": usage.costs(root / "grade287", grades),
        },
    }
    info["summary"] = derive(info)
    need(info["summary"] == score.summarize(marks))
    return info


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and derive(data) == data["summary"])
    return data


if __name__ == "__main__":
    print(h.encode(check()["summary"]["totals"]))
