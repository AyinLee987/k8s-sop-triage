"""Verify both passes against the registered prompts before scoring or export."""

from collections import Counter

from scripts import cart_log_plan as p
from scripts import cart_log_score as score

need, h = p.need, p.h
DOC = p.DOC.with_name("CART_LOG_RUN.json")
DIGEST = "e25e321e98f6a9b045b2e4e6d5da288dbb05188a64c13253609db328cd7ea2c0"


def unpack(report):
    plan = p.verified()
    need(report.keys() == {"plan", "first", "second"} and report["plan"] == p.DIGEST)
    cases = plan["inputs"]
    answers = {k: {arm: [None, None] for arm in p.ARMS} for k in cases}
    issues = Counter()
    readings = []
    prior = {}
    for i, step in enumerate(["first", "second"]):
        r = report[step]
        if i and not prior:
            need(r is None)
            break
        task = p.stage(cases, plan["order"][i], i, prior)
        need(r.keys() == {"seal", "jobs", "records"})
        need(r["seal"] == task.seal() and r["jobs"] == task.jobs)
        need(r["records"].keys() == task.jobs.keys())
        for job, (k, arm) in task.jobs.items():
            observation = r["records"][job]
            need(observation.keys() == {"marks", "issue", "usage", "time"})
            readings.append(observation)
            item = observation["marks"]
            if observation["issue"]:
                need(item is None)
                issues[observation["issue"]] += 1
                continue
            need(item.keys() == {*p.FIELDS, "sha"})
            need(len(item["sha"]) == 64)
            p.mark({**{n: item[n] for n in p.FIELDS}, "evidence": "present"})
            answers[k][arm][i] = item
            if not i:
                prior[k, arm] = item

    tokens = [x["usage"] for x in readings if x["usage"] is not None]
    cost = {
        "calls": len(readings),
        "issues": dict(issues),
        "seconds": round(sum(x["time"] for x in readings), 3),
        "usage_present": len(tokens),
        "tokens": [sum(t[i] for t in tokens) for i in range(3)],
    }
    return answers, cost


def simple(cases):
    panels = p.cards(cases)
    out = {}
    for key in cases:
        votes = []
        for n in range(2):
            shown = panels[key, "all", n]
            trace = shown["调用记录"]["请求号"]
            relevant = [v for v in shown["购物车完成日志"] if v["请求号"] == trace]
            need(len(relevant) <= 1)
            side = "unknown"
            if relevant:
                side = "inner" if relevant[0]["处理毫秒"] >= 100 else "outer"
            votes.append(side)
        out[key] = votes
    return out


def analyze(report):
    answers, cost = unpack(report)
    cases = p.verified()["inputs"]
    return {"cost": cost, "simple": simple(cases), "score": score.score(cases, answers)}


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST)
    return d


def collect(root):
    run = p.play(root)
    unpack(run)
    return run
