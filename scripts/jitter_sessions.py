"""R318. Compare the R316 F handoff with the same handoff plus two TCP windows."""

from __future__ import annotations

import json
from math import isfinite
from random import Random

from scripts import jitter_audit as audit
from scripts import probe_timing_sessions as p

h, need = audit.h, audit.need
q, s = p.q, p.s
CASES = audit.CASES
ARMS = ("F", "G")
SEED = 202612318
FOLDER = "jitter318"
WINDOWS = ("healthy", "incident")
COUNTS = ("fast", "slow", "unknown", "retransmitted")
MEDIANS = ("connect_median_ms", "rtt_median_ms")
TCP_NOTE = (
    "独立TCP建连由压测 Pod 直连各 gRPC 检查端口。healthy 为较早的健康对照窗，incident 为工单采样窗。"
    "每窗每端 12 次，约每 12 秒一次，超时 1 秒。只建连，不发送 RPC，也未复用业务连接。"
    "单调钟建连耗时与建连后内核 TCP_INFO 的平滑 RTT 共用内核，计时范围不同。"
    "批次墙钟跨度与单调计时可能不一致，只看单笔大致分档，不作跨钟减法，快建连不能排除业务网络问题。"
    "建连成功、连接已建立、RTT 为正、无重传且本次墙钟未倒退、两钟增量相差不超过 10 ms 时，"
    "两值均不超过 20 ms 计 fast，均至少 150 ms 计 slow，其他情况均计 unknown。"
    "retransmitted 为检测到重传的连接数，包含在 unknown 内。"
    "connect_median_ms 取全部成功连接的耗时中位数，rtt_median_ms 取已建立且有正值的 RTT 中位数，"
    "单位均为毫秒，缺测不补零。"
)


def rules():
    need(CASES == p.CASES)
    return h.digest([p.rules(), TCP_NOTE, WINDOWS, COUNTS, MEDIANS, ARMS, SEED])


def check_bins(row):
    """Allow only the six published measurements. Unknown includes missing readings."""
    need(type(row) is dict and row.keys() == {*COUNTS, *MEDIANS})
    need(all(type(row[k]) is int and 0 <= row[k] <= 12 for k in COUNTS))
    need(row["fast"] + row["slow"] + row["unknown"] == 12)
    need(row["retransmitted"] <= row["unknown"])
    for k in MEDIANS:
        value = row[k]
        if value is None:
            need(row["unknown"] == 12)
        else:
            need(type(value) in (int, float) and isfinite(value) and value >= 0)
    if row["connect_median_ms"] is None:
        need(row["rtt_median_ms"] is None and row["retransmitted"] == 0)


def connections(item):
    views = item["connections"]
    need(type(views) is dict and views.keys() == set(WINDOWS))
    for view in views.values():
        if view is not None:
            need(type(view) is dict and view.keys() == audit.prev.fx.PORTS.keys())
            for row in view.values():
                check_bins(row)
    return views if None not in views.values() else None


def prompt(paper, arm):
    need(arm in ARMS)
    text = p.prompt(paper, "F")
    if arm == "F":
        return text
    views = connections(paper)
    need(views is not None)
    obj = json.loads(text.removeprefix(q.REQUEST))
    table = obj["附表"]
    table["说明"] += TCP_NOTE
    found = []
    for row in table["rows"].values():
        if row["mode"] == "grpc":
            service = row["service"]
            need(service in views["healthy"])
            row["独立TCP建连"] = {w: views[w][service] for w in WINDOWS}
            found.append(service)
    need(sorted(found) == sorted(views["healthy"]))
    text = q.REQUEST + "\n" + h.encode(obj)
    h.safe(text)
    return text


def plan(item):
    if not item["observed"]["passed_to_grader"] or item["access"]["leak"]:
        return {}
    if connections(item) is None:
        return {"F": "F"}
    return {"F": "F", "G": "G"}


def schedule(items):
    need(set(items) == set(CASES))
    mapping = {k: plan(items[k]) for k in CASES}
    rng = Random(SEED)
    jobs = []
    for i in (1, 2):
        group = [[k, a, i] for k in CASES for a in mapping[k]]
        rng.shuffle(group)
        jobs.extend(group)
    need(len(jobs) <= 16)
    return mapping, q.t.numbered(jobs)


def revisions(papers):
    mapping, jobs = schedule(papers)
    variants = {(k, a): prompt(papers[k], a) for k in CASES for a in mapping[k]}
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
        (k, "original", 1): papers[k]["answer"] for k in CASES if lock["mapping"][k]
    }
    answers.update({job: rec["report"] for job, rec in raw.items()})
    bound(root)
    return rows, answers


def grade_order(available):
    keys = sorted(available)
    eligible = {(k, "original", 1) for k in CASES}
    eligible.update((k, a, i) for k in CASES for a in ARMS for i in (1, 2))
    need(len(keys) == len(set(keys)) <= 20 and set(keys) <= eligible)
    rng = Random(SEED + 1)
    return q.t.numbered(
        [[*key, i] for i in (1, 2) for key in rng.sample(keys, len(keys))]
    )


def grades(answers):
    jobs = grade_order(answers)
    return q.t.Stage(
        h.EDITOR,
        q.grade.SHAPE,
        jobs,
        {j: p.grade_prompt(k, answers[k, a, i]) for j, (k, a, i, _) in jobs.items()},
        lambda _, v: q.grade.inspect("FL08", v),
    )


def execute(root, lock, *, run=False):
    # Reopen the sealed revisions. Only the grading stage may run here.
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
