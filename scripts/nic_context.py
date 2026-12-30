"""R267. Restore omitted tool responses in the original issued order."""

from __future__ import annotations

from collections import Counter
from random import Random

from scripts import nic_ablation_score as prev
from scripts import sop_exposure as sop

q, m, h, need = prev.q, prev.m, prev.h, prev.need
ARMS = ("base", "logs", "skills", "both")
SIGN = "7bab750ebf2debb33b13bd25d012991c728e038830beaf14b7b7163e91dec79e"
SEED = 2026123267
SERVICES = sorted(m.SERVICES)
GUIDES = (
    "boutique-triage-overview",
    "boutique-frontend",
    "boutique-productcatalogservice",
)
INVALID = {
    ("FL09-r1", 26): "kubernetes_tabular_query",
    ("FL04-r2", 29): "fetch_pod_logs",
}


def prepare(case, history, archive):
    ticket, base, _ = q.selection(history)
    docs = sop.receipts(history, archive, sop.library())
    need(set(docs) == set(GUIDES[: 3 if case == "FL09-r1" else 2]))
    need(all(len(rows) == 1 and rows[0][-1] == "full" for rows in docs.values()))
    saved = {c["tool_call_id"]: c for c in archive}
    extra, skills, bounds, failures = {}, {}, {}, {}
    targets, names = {}, {}
    ignored = []
    for pos, c, r in m.tool_coach._arrivals(history, latest_only=False):
        i = pos["issued"]
        a = saved[c["id"]]
        name = c["function"]["name"]
        body = r["content"]
        if name == "TodoWrite":
            ignored.append(i)
            continue
        need(i not in bounds)
        status = a["result"]["status"]
        if i in base:
            need(base[i] == (name, body))
        elif name == "fetch_skill":
            skills[i] = (name, body)
        else:
            need(name == "fetch_pod_logs")
            extra[i] = (name, body)
        bounds[i] = None
        try:
            args = m.parse_object(c["function"]["arguments"])
        except ValueError:
            need(INVALID.get((case, i)) == name)
            failures[i] = "bad_args" if status == "success" else "error_args"
            if name == "fetch_pod_logs":
                targets[i] = -1
            continue
        if i in extra:
            t = [
                j
                for j, s in enumerate(SERVICES)
                if args["pod_name"].startswith(s + "-")
            ]
            need(len(t) == 1)
            targets[i] = t[0]
        if i in skills:
            names[i] = GUIDES.index(args["skill_id"])
        need(sop.query_arguments.receipt_consistent(a, c, r))
        if status != "success":
            need(status in ("no_data", "error") and name == "fetch_pod_logs")
            failures[i] = status
            continue
        issue, text = m.tool_evidence.unpack(
            body, args, c["id"], name, require_echo=True
        )
        need(
            not issue
            and text
            and body.endswith(text)
            and m.tool_evidence.status_ok(r, "success")
        )
        need(not m.tool_evidence.result_problem(a, args, message=r))
        need(a["result"]["data"].replace("\r\n", "\n") == text)
        if i not in skills:
            bounds[i] = len(body) - len(text)
    need(ignored == ([3] if case == "FL09-r1" else []))
    need(len(bounds) + len(ignored) == len(saved))
    meta = {
        "base": sorted(base),
        "logs": [[i, targets[i]] for i in sorted(extra)],
        "skills": [[i, names[i]] for i in sorted(skills)],
        "skipped": ignored,
        "unmeasured": [[i, failures[i]] for i in sorted(failures)],
    }
    return ticket, base, extra, skills, bounds, meta


def combine(base, extra, skills, arm):
    need(
        arm in ARMS
        and len(base | extra | skills) == len(base) + len(extra) + len(skills)
    )
    logs = extra if arm in ("logs", "both") else {}
    guides = skills if arm in ("skills", "both") else {}
    return dict(sorted((base | logs | guides).items()))


def parse(shown, bounds, extra, skills, result):
    marks = q.parse(shown, result)
    states = []
    origins = []
    key = False
    for r in result["evidence"]:
        i, v = r["page"], r["quote"]
        state = prev.cite(shown, bounds, i, v)
        source = (
            "missing"
            if i not in shown
            else "guide"
            if i in skills
            else "log"
            if i in extra
            else "base"
        )
        if source == "guide" and state != "absent":
            state = "guide"
        if state in ("unique", "multiple") and "EXTRA_LATENCY" in v and "290ms" in v:
            key = True
        states.append(state)
        origins.append(source)
    return {**marks, "citations": states, "origins": origins, "verified_config": key}


def design():
    rng = Random(SEED)
    jobs = []
    for rep in (1, 2):
        turns = {k: rng.sample(ARMS, len(ARMS)) for k in q.CASES}
        for j in range(len(ARMS)):
            jobs.extend(
                [k, turns[k][j], rep] for k in rng.sample(q.CASES, len(q.CASES))
            )
    return q.t.numbered(jobs)


def originals():
    shapes, old = q.setup()
    need(h.digest([shapes, old.seal()]) == q.SIGN)
    return {
        case: old.prompts[j]
        for j, (case, arm, _) in old.jobs.items()
        if arm == "original"
    }


def setup():
    old = originals()
    data, views, info = {}, {}, {}
    for case, x, arc in m.redecision.histories():
        if case not in q.CASES:
            continue
        ticket, base, extra, skills, bounds, meta = prepare(case, x, arc)
        info[case] = meta
        data[case] = bounds, extra, skills
        for arm in ARMS:
            pages = combine(base, extra, skills, arm)
            views[case, arm] = q.display(ticket, pages, "original")
        need(views[case, "base"][0] == old[case])
    need(set(info) == set(q.CASES))
    jobs = design()
    prompts = {j: views[case, a][0] for j, (case, a, _) in jobs.items()}
    need(len(jobs) == 48 and len(set(prompts.values())) == 24)
    need(
        [
            sum(len(v[field]) for v in info.values())
            for field in ("base", "logs", "skills", "skipped")
        ]
        == [94, 83, 13, 1]
    )
    counts = Counter(s for v in info.values() for _, s in v["unmeasured"])
    need(counts == Counter(no_data=26, error=1, error_args=1, bad_args=1))

    def decode(j, result):
        k, a, _ = jobs[j]
        return parse(views[k, a][1], *data[k], result)

    return info, q.t.Stage(h.EXECUTOR, q.SHAPE, jobs, prompts, decode)


def execute(root, *, run=False):
    info, stage = setup()
    need(h.digest([info, stage.seal()]) == SIGN and stage.model == "gpt-6.2-sol")
    folder = root / "context267a"
    if run:
        folder.mkdir()
    rows = q.sessions.execute(stage, folder, run)
    need({p.name for p in folder.iterdir() if p.is_dir()} == stage.jobs.keys())
    need(
        sum(p.stat().st_size for p in folder.rglob("*") if p.is_file()) < 128 * 1024**2
    )
    return {"selected": info, "rows": q.sessions.project(rows)}
