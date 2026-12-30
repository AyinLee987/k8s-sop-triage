"""R316. Paired revisions with and without independent connection timings."""

from __future__ import annotations

from copy import deepcopy
from random import Random

from scripts import probe_timing_audit as audit

p, h, need = audit.prev, audit.h, audit.need
q, s = p.q, p.s
CASES = audit.CASES
ARMS = (*p.ARMS, "G")
SEED = 202612316
TCP_NOTE = "同一采样时段内，另从压测 Pod 向配置了 gRPC 存活检查的 Pod 的该端口做独立 TCP 建连。每端 12 次，间隔约 12 秒，每次超时 1 秒。只建连，不发 RPC。成功中位数的单位为毫秒，慢次数只含成功中超过 100 毫秒的连接。此起点与节点探针不同，也没有复用实际业务连接，不能逐笔相减。"
APP_REASON = "投入的是推荐服务端应用处理前的等待，业务与健康检查均经过，未在网络注入延迟。服务端在业务接收日志之前的处理、拦截、分派或应用排队均属应用侧。仅说发生在入口之前而不区分路径和进程，不能当作已经指明机制。"
FOLDER = "timing316"
CLOCK_NOTE = "单次连接耗时按容器单调钟计，clock_uncertain 为连接期间两钟增量相差超过 10 毫秒的笔数，有此类样本的端口不能定论。"
SUPPLEMENT = "本批墙钟与单调计时核对未通过，仅有同窗执行边界与各轮单调计时可核，连接数据只能作补充观察。"


def reference(case):
    need(case in CASES)
    truth = deepcopy(q.grade._truth("FL08")[0])
    (second,) = truth["also"]
    need(second["object"]["name"] == audit.fx.NAME and second["mechanism"] == "network")
    need(truth["decidable"] and second["decidable"])
    if audit.fx.CASES[case] == "app":
        second.update(
            {
                "type": "app_delay",
                "mechanism": "app",
                "explanation": APP_REASON,
                "decidable_why": "这里逐项比较答卷与受控干预的机制是否一致，拿不到足够证据时仍保留原文的如实未定并单列。",
                "evidence": [
                    "测试操作者在推荐进程内对健康和业务请求进入处理前分别施加等待。",
                    "同一次发布仍有购物车限流，没有推荐网络注入。",
                ],
            }
        )
    return truth


def grade_prompt(case, report):
    original = q.grade.prompt("FL08", report)
    before = h.encode(q.grade._truth("FL08")[0])
    need(original.count(before) == 1)
    text = original.replace(before, h.encode(reference(case)))
    h.safe(text)
    return text


def rules():
    need(s.rule() == s.RULE)
    return h.digest(
        [
            s.RULE,
            p.NOTE,
            TCP_NOTE,
            CLOCK_NOTE,
            SUPPLEMENT,
            ARMS,
            SEED,
            [reference(k) for k in CASES],
        ]
    )


def prompt(paper, arm):
    need(arm in ARMS)
    old = q.prompt(paper, "C")
    if arm == "C":
        return old
    new = deepcopy(paper)
    seen = set()
    for proof in paper["recovered"]:
        i = proof["index"]
        need(i not in seen)
        seen.add(i)
        # Recheck every recovered row against the unaltered eligible measurement.
        p.variant(paper, proof, "D")
        if arm in ("D", "F", "G"):
            new["probe"]["rows"][i - 1]["slow"] = proof["counter"]["slow"]
    text = q.prompt(new, "C")
    if arm in ("E", "F", "G"):
        need(text.count(q.LEGEND) == 1)
        text = text.replace(q.LEGEND, q.LEGEND + p.NOTE)
    if arm == "G":
        import json

        obj = json.loads(text.removeprefix(q.REQUEST))
        table = obj["附表"]
        table["说明"] += TCP_NOTE
        if paper.get("clock", {}).get("type") in ("primary", "supplement"):
            table["说明"] += CLOCK_NOTE
            if paper["clock"]["type"] == "supplement":
                table["说明"] += SUPPLEMENT
        measured = paper["tcp"]
        need(measured and measured.keys() == audit.fx.PORTS.keys())
        found = []
        for v in table["rows"].values():
            if v["mode"] == "grpc":
                v["独立TCP建连"] = measured[v["service"]]
                found.append(v["service"])
        need(sorted(found) == sorted(measured))
        text = q.REQUEST + "\n" + h.encode(obj)
    h.safe(text)
    return text


def plan(item):
    if not item["observed"]["passed_to_grader"] or item["access"]["leak"]:
        return {}
    arms = {a: a for a in ARMS}
    if not item["recovered"]:
        arms.update({"D": "C", "F": "E"})
    if not item["tcp"]:
        del arms["G"]
    return arms


def schedule(items):
    need(set(items) == set(CASES))
    assignments = {k: plan(items[k]) for k in CASES}
    rng = Random(SEED)
    jobs = []
    for i in (1, 2):
        group = [[k, a, i] for k in CASES for a in sorted(set(assignments[k].values()))]
        rng.shuffle(group)
        jobs.extend(group)
    need(len(jobs) <= 40)
    return assignments, q.t.numbered(jobs)


def revisions(papers):
    assignments, jobs = schedule(papers)
    variants = {}
    for k, arms in assignments.items():
        distinct = set(arms.values())
        for a in sorted(distinct):
            variants[k, a] = prompt(papers[k], a)
        need(len({variants[k, a] for a in distinct}) == len(distinct))
        for a, b in arms.items():
            if a != b:
                need(prompt(papers[k], a) == variants[k, b])
    return q.t.Stage(
        h.EXECUTOR,
        q.SHAPE,
        jobs,
        {j: variants[k, a] for j, (k, a, _) in jobs.items()},
        lambda j, v: q.inspect(papers[jobs[j][0]], "C", v),
    )


def freeze(papers):
    stage = revisions(papers)
    observations = {k: audit.project(papers[k]) for k in CASES}
    arms, jobs = schedule(observations)
    need(jobs == stage.jobs)
    return {
        "observations": observations,
        "mapping": arms,
        "order": jobs,
        "revision_digest": h.digest(stage.seal()),
        "rule": rules(),
        "runner": audit.RUNNER,
        "operator": audit.OPERATOR,
    }


def bound(root):
    usage = sum(
        f.stat().st_size
        for k in (FOLDER, audit.FOLDER)
        for f in (root / k).rglob("*")
        if f.is_file()
    )
    need(usage < 512 * 1024**2)
    return usage


def review(root, lock, *, run=False):
    bound(root)
    papers = audit.complete(root / audit.FOLDER)
    need(freeze(papers) == lock)
    stage = revisions(papers)
    folder = root / FOLDER
    if run:
        folder.mkdir(exist_ok=True)
    raw, rows = s.session(stage, folder / "reviews", run=run)
    answers = {
        (k, "original", 1): v["answer"]
        for k, v in papers.items()
        if v["answer"] and plan(v)
    }
    answers.update({job: rec["report"] for job, rec in raw.items()})
    bound(root)
    return rows, answers


def grade_order(available):
    rng = Random(SEED + 1)
    keys = sorted(available)
    need(len(keys) <= 44)
    return q.t.numbered(
        [[*key, i] for i in (1, 2) for key in rng.sample(keys, len(keys))]
    )


def grades(answers):
    jobs = grade_order(answers)
    # Objects, order and strict decidability match FL08. The grade parser only
    # consumes those three fields, never the name of the true mechanism.
    return q.t.Stage(
        h.EDITOR,
        q.grade.SHAPE,
        jobs,
        {j: grade_prompt(k, answers[k, a, i]) for j, (k, a, i, _) in jobs.items()},
        lambda _, v: q.grade.inspect("FL08", v),
    )


def execute(root, lock, *, run=False):
    rows, answers = review(root, lock)
    stage = grades(answers)
    _, judged = s.session(stage, root / FOLDER / "grades", run=run)
    bound(root)
    return {
        "reviews": rows,
        "labels": [
            {"job": list(k), "roots": s.source.labels(answers[k])}
            for k in sorted(answers)
        ],
        "grade_digest": h.digest(stage.seal()),
        "jobs": stage.jobs,
        "grades": judged,
    }
