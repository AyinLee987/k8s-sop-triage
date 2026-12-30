"""R326. Replay measured evidence from the matching investigation only."""

from scripts import history_error_scope as event
from scripts import priority_review as old
from scripts import quota_signal as quota

h, need = old.h, old.require
SOURCE = quota.source
CASES = tuple(f"{case}-r{i}" for case in ("FL08", "FV08") for i in (1, 2, 3))
PRIMARY = CASES[0]
DOC = quota.DOC.with_name("JOINT_HANDOFF_INPUT.json")
DIGEST = "d0612fae947dd2b8e517c51e6c4207f4f2f05ad39ff613423f0c719ddfe44b3f"


def cpu(data, prior):
    """Use all eligible services in the first batch, even a tied set."""
    pick = prior["choices"]["paired"]
    if not pick:
        return []
    t = pick["visible"]
    rows = []
    for svc in pick["names"]:
        versions = [r for r in data["rs"] if r[1] == svc and r[0][2] <= t]
        reason, v = quota.merge(versions)
        need(reason == "drop")
        metric = sorted(
            (p, n, d, w)
            for p, s, i, n, d, w in data["readings"]
            if s == svc and v["version"] == i and n and d and p[2] <= t
        )
        p, n, d, w = metric[0]
        need(max([p[2], *(pos[2] for pos, *_ in versions)]) == t)
        rows.append(
            {
                "service": svc,
                "seen": t,
                "method": v["method"],
                "basis": v["basis"],
                "limits": v["limits"],
                "requests": v["requests"],
                "sample": [p[0], n, d, w],
            }
        )
    return rows


def errors(raw):
    prefix = event.a.io.evidence_history(raw)[:-1]
    start = event.a.estimate(prefix)
    arrivals = event.a.tool_coach._arrivals(prefix, latest_only=False)
    index = event.c._read_pages(arrivals, fill_log_default=True)
    working = event.observe(prefix).pending
    sources = {p["issued"]: p["visible_from"] for p, _, _ in arrivals}
    clocks = [event.select(index, start + off * event.a.NS)[0] for off in (-30, 0, 30)]
    need(clocks[1] == working)
    out = []
    for key, pos in sorted(working.items(), key=lambda kv: (kv[1].issued, kv[1].line)):
        x = index[1][key, event.vf._ERROR]
        method = x["http.req.method"]
        route = x["http.req.path"]
        cause = x["error"].split(":", 1)[0]
        # Published manifest is limited to these observed route and message classes.
        need((method, route) in (("GET", "/cart"), ("POST", "/cart/checkout")))
        need(cause in ("failed to get shipping quote", "failed to complete the order"))
        out.append(
            {
                "request": pos.issued,
                "line": pos.line,
                "seen": sources[pos.issued],
                "method": method,
                "route": route,
                "tag": cause,
                "offset_ms": (pos.end - start) // 10**6,
            }
        )
    return {
        "events": out,
        "sensitivity": [len(x) for x in clocks],
        "same_ids": all(x == working for x in clocks),
    }


def inputs():
    meta = SOURCE.verified()
    prior = quota.verified()
    papers = old.inputs()
    need(
        h.digest(old.reviews(papers).seal()) == old.REVIEW
        and old.rule() == old.GRADE_RULE
    )
    data = {}
    for _, items in SOURCE.priority.inputs():
        for case, raw in items:
            if case not in CASES:
                continue
            need(case not in data and papers[case] == old.paper(raw))
            need(meta[case] == SOURCE.collect(raw))
            data[case] = {"cpu": cpu(meta[case], prior[case]), **errors(raw)}
    need(data.keys() == set(CASES))
    return {
        "sources": [SOURCE.DIGEST, quota.DIGEST, old.REVIEW, old.GRADE_RULE],
        "scenes": {k: data[k] for k in CASES},
    }, {k: {f: papers[k][f] for f in ("原工单", "原稿")} for k in CASES}


CPU_NOTE = "原调查中首次同时看见的两版 ReplicaSet 业务容器 server 限额下降和同名新版 Pod 正限流周期。limits 是早版到晚版的毫核，method 为相邻修订或仅创建先后，basis 表示旧版副本 0、新版副本 1 的读数来源 spec 或 status。requests 是相关原查询序号。sample 为指标请求序号、被限流周期数、总周期数、窗口秒数。seen 是可同时读取的轮次。名称匹配未经 UID 核验，Pod 指标可能含边车，短窗不保证与监控同窗，不足以证明具体容器或请求受到影响。"
TIME_NOTE = "原调查返回的前端 request error 摘录，仅列通过既有背景过滤、按请求标识去重、未见同一标识完成行且比估计起点早 60 秒以上的记录。request 是查询序号，line 是页内行号，seen 是可见轮次，tag 为错误首段。offset_ms 为报错相对估计起点的毫秒差。估计起点用工单时钟减监控跨度，非精确监控边界。未见完成行不能确定最终响应状态、独立用户数或影响是否持续。"


def sheet(scene, arm):
    need(arm in ("N", "Q", "E", "J"))
    blocks = []
    if arm in ("Q", "J") and scene["cpu"]:
        blocks.append((CPU_NOTE, scene["cpu"]))
    if arm in ("E", "J") and scene["events"]:
        blocks.append((TIME_NOTE, scene["events"]))
    return [
        {
            "说明": note,
            "记录": {
                ("V" if note == CPU_NOTE else "L") + f"{j + 1:02}": r
                for j, r in enumerate(rows)
            },
        }
        for note, rows in blocks
    ]
