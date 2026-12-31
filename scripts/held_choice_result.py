"""Serial collection and strict receipt verification for R381."""

from statistics import median

from scripts import held_choice as t
from scripts import held_choice_metrics as metrics

h, need, s = t.h, t.need, t.runner.q.sessions
DOC = t.DOC.with_name("HELD_CHOICE_RESULT.json")
DIGEST = "a13bf3ef5525a0902f56a63575c0c77e4051c3da92c731084dbe2b949a3e6e48"


def cases(plan):
    labels = t.old.rpc.references.verified()["new_labels"]
    rules = t.lock.verified()["rules"]
    result = {
        k: {**row, "target": labels[k]["service"], "interface": rules[k]["operation"]}
        for k, row in plan["cases"].items()
    }
    allowed = [v["target"] for v in result.values() if v["target"] in (v["T"], v["M"])]
    need(len(set(allowed)) >= 2)
    return result


def play(root, rep, run=False):
    plan, stages = t.prepare()
    need(plan == t.verified() and rep in (1, 2))
    cases(plan)
    if rep == 2:
        need(score([play(root, 1)])["decision"]["repeat"])
    stage = stages[rep - 1]
    folder = root / t.FOLDER / str(rep)
    if run:
        folder.mkdir(parents=True, exist_ok=False)
    s.lock(folder / "freeze.json", stage.seal(), run)
    records = {}
    for j, text in stage.prompts.items():
        path = folder / j
        if run:
            s.cli._run(
                path,
                {
                    "schema": stage.schema,
                    "input": {"prompt": text, "model": stage.model, "effort": "high"},
                },
                h.arguments(path, stage.model, False),
            )
        row = s.audit.session(
            path,
            stage.model,
            stage.schema,
            text,
            lambda v, slot=j: stage.decode(slot, v),
        )
        records[j] = {k: row[k] for k in ("issue", "time", "marks", "usage")}
    s.lock(folder / "summary.json", records, run)
    return {"input": t.DIGEST, "rep": rep, "records": records}


def score(packets):
    need(len(packets) in (1, 2))
    plan = t.verified()
    rows = cases(plan)
    names = t.lock.r.data.keys()
    passes = []
    costs = []
    for i, p in enumerate(packets):
        jobs = plan["passes"][i]["jobs"]
        rec = p["records"]
        need(p["rep"] == i + 1 and p["input"] == t.DIGEST and rec.keys() == jobs.keys())
        answers = {k: {} for k in rows}
        for j, (k, a) in jobs.items():
            item = rec[j]
            need(bool(item["issue"]) == (item["marks"] is None) and a not in answers[k])
            answers[k][a] = None if item["issue"] else t.decode(names, item["marks"])
        use = [v["usage"] for v in rec.values() if v["usage"] is not None]
        need(
            all(
                len(u) == 3
                and all(type(n) is int and n >= 0 for n in u)
                and u[0] >= u[2]
                for u in use
            )
        )
        costs.append(
            {
                "jobs": len(jobs),
                "costed": len(use),
                "tokens": [sum(u[j] for u in use) for j in range(3)],
                "median_seconds": median(v["time"] for v in rec.values()),
            }
        )
        passes.append(answers)
    result = metrics.decide(rows, passes)
    return {"rows": rows, "answers": passes, "usage": costs, "decision": result}


def collect(root):
    packets = [play(root, 1)]
    if score(packets)["decision"]["repeat"]:
        packets.append(play(root, 2))
    result = score(packets)
    need(not result["decision"]["repeat"])
    return {"packets": packets, "result": result}


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and obj["result"] == score(obj["packets"]))
    return obj["result"]
