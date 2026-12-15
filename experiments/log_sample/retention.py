"""Retrospective: separate a missed retrieval opportunity from missing evidence."""

from __future__ import annotations

import json

from triage import matched_bounds as bounds
from triage.remediate import CHECKOUT, describe
from triage.request_sample import completions

from . import evaluate


def _all_matches(world, *, original=False):
    """Optimistic pool of every retained exact match, even with another conflicting row."""
    stats, index, _ = evaluate.observe(world["poll"], world["seconds"])
    known = {}
    body = "\n".join(json.dumps(row) for _, row in world["stream"])
    answers = []
    for req, item in completions(body):
        match = item is not None and index.classify(req, item, stats["requests"]) == "matched"
        answers.append(match)
        if match:
            known[req] = (item.path == CHECKOUT, item.ms)
    if len(answers) != len(world["stream"]):
        raise ValueError("expected fully parseable simulated completions")
    result = bounds.infer(evaluate._public(stats), list(known.values()))
    if not result:
        raise ValueError("invalid full retained evidence")
    return (
        {"matched": len(known), "matched_slow": sum(ms >= 180 for _, ms in known.values()), **result},
        (describe(stats, checkout=True), world["delay"], world["limit"], tuple(answers), None if original else stats),
    )


def assess(result, worlds, *, original=False):
    """All evidence here is post hoc. Nothing flows back to query selection."""
    rows, pairs = result["records"], result["opposite_pairs"]
    keys = [key for pair in pairs for key in pair]
    if set(worlds) != set(rows) or sorted(rows) != sorted(keys) or any(len(pair) != 2 for pair in pairs):
        raise ValueError("need a complete paired bank")
    retained, private = {}, {}
    for key, row in rows.items():
        pool, private[key] = _all_matches(worlds[key], original=original)
        if (
            pool["decision"] not in (row["truth"], "unknown")
            or not pool["low"] <= row["slow_orders"] <= pool["high"]
        ):
            raise ValueError("invalid retained proof")
        retained[key] = pool
    if any(private[a][-1] != private[b][-1] for a, b in pairs):
        raise ValueError("different internal monitor counters in paired samples")
    twins = [
        [a, b] for a, b in pairs if private[a] == private[b] and worlds[a]["stream"] == worlds[b]["stream"]
    ]
    for a, b in twins:
        if rows[a]["paths"] != rows[b]["paths"] or rows[a]["truth"] == rows[b]["truth"]:
            raise ValueError("invalid indistinguishable pair")
    missed = {}
    for arm in result["summary"]:
        gaps = []
        for key, row in rows.items():
            decision = row["paths"][arm][-1]["decision"]
            if retained[key]["decision"] == "unknown":
                if decision != "unknown":
                    raise ValueError("a partial transcript beats full retained evidence")
            elif decision == "unknown":
                gaps.append(key)
        missed[arm] = gaps
    return {
        "identical_pairs": twins,
        "pool_unknown": sum(pool["decision"] == "unknown" for pool in retained.values()),
        "pool_complete_pairs": sum(all(retained[k]["decision"] != "unknown" for k in pair) for pair in pairs),
        "pool": retained,
        "missed": missed,
    }


def compare(result, trial="complement", reference="adaptive"):
    """Do not hide regressions in a difference of totals."""

    def known(row, arm):
        return row["paths"][arm][-1]["decision"] != "unknown"

    return {
        "gained": [k for k, r in result["records"].items() if known(r, trial) and not known(r, reference)],
        "lost": [k for k, r in result["records"].items() if known(r, reference) and not known(r, trial)],
    }


def experiment(api, bank, *, original=False):
    from . import complement, stress_worlds

    seed, n = {"development": complement.DEVELOPMENT, "replication": complement.REPLICATION}[bank]
    worlds = stress_worlds.fixtures(seed, n, original=original)
    data = evaluate.run(api, worlds, arms=complement.ARMS, choose=complement.choose)
    return annotate(data, worlds, bank, seed, original=original)


def annotate(data, worlds, bank, seed, *, original=False):
    check = assess(data, worlds, original=original)
    return {
        **data,
        "stress": {
            "bank": bank,
            **({} if original else {"generation": "status-aligned-v2"}),
            "seed": seed,
            "retention": check,
            "comparison": compare(data),
            "orders": {
                key: sum(row["http.req.path"] == CHECKOUT for row in world["poll"])
                for key, world in worlds.items()
            },
        },
    }


def markdown(result):
    from .report import ARM

    details = result["stress"]
    test = details["bank"] == "replication"
    bank = "另取随机种子的复验" if test else "开发样本"
    comp, check = details["comparison"], details["retention"]
    n = result["cases"]
    lines = [
        f"# 数据量增大后，补查哪些日志仍有用 · {bank}",
        "",
        (
            f"按新规则补查时，{n} 题中有 {n - result['summary']['complement']['unresolved']} 题能由本地采集核验。"
            f"与原补查策略逐题对照，新增 {len(comp['gained'])} 题，失去 {len(comp['lost'])} 题。"
        ),
        "",
        (
            f"随机种子为 {details['seed']}，共 {len(result['opposite_pairs'])} 对，每对的摘要、查询延迟与上限相同，"
            "正确判断相反。每题 300 至 480 笔合成请求，慢请求按至少 180 毫秒计。"
            "所有策略先查最近一段，最多四次查询。每次查询后可见的日志与原监控样本逐笔对应，"
            "配对结果只供复核器回看。没有运行大模型。"
        ),
        "",
        "| 查法 | 调用 | 展示行 | 返回字节 | 支持 | 反驳 | 未知 | 两题都能判定的对数 | 留存日志本可核实但此查法未核实 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    if details.get("generation") == "status-aligned-v2":
        lines[4:4] = ["本版逐对核对了全部监控计数。交换耗时的两条请求具有相同的 HTTP 状态。", ""]
    names = {**ARM, "complement": "慢请求不足时补查全部下单"}
    for name, row in result["summary"].items():
        lines.append(
            f"| {names[name]} | {row['calls']} | {row['shown']} | {row['bytes']} | "
            f"{row['supported']} | {row['refuted']} | {row['unresolved']} | {row['complete_pairs']} | "
            f"{len(check['missed'][name])} |"
        )
    lines.extend(
        [
            "",
            "## 哪些差异来自留存证据",
            "",
            (
                "事后取出留存日志中所有能与原采集逐笔匹配的不同请求，忽略工具显示上限。"
                "即使同一标识出现冲突版本，只要其中一条完全匹配，也纳入这次乐观估计。"
                f"在这些条件下，本复核器仍有 {check['pool_unknown']} 题无法判定，"
                f"能判定同一对中两道题的有 {check['pool_complete_pairs']} 对。"
                "这个对照只覆盖当前证明规则。"
            ),
            "",
            (
                f"其中 {len(check['identical_pairs'])} 对具有更强的限制。这些题的完整留存日志、公开摘要、"
                "查询时刻、上限以及每一行能否匹配的结果完全相同。"
                "仅凭这些输入，任意查法都不能区分同一对的两种真值。"
            ),
            "",
            "## 替换第三次查询",
            "",
            (
                "先筛原时段的慢请求。若该页没有被截断，但慢请求数量少于摘要，新策略改查原时段的全部下单，"
                "包括快下单。其他分支沿用原策略。下表列出前后能否核实发生变化的个例。"
            ),
            "",
            "| 场景 | 总请求 | 下单 | 慢请求 | 原范围 | 新范围 | 实际慢下单 |",
            "|---|---:|---:|---:|---|---|---:|",
        ]
    )
    for key in (*comp["gained"], *comp["lost"]):
        case = result["records"][key]
        a, b = (case["paths"][arm][-1] for arm in ("adaptive", "complement"))
        lines.append(
            f"| {key} | {case['requests']} | {details['orders'][key]} | {case['slow']} | "
            f"{a['low']} 至 {a['high']} | {b['low']} 至 {b['high']} | {case['slow_orders']} |"
        )
    lines.extend(
        [
            "",
            "本实验测量检索后可核对的证据，不能换算成排障成功率、线上调用成本或已修复的事故数。",
        ]
    )
    return "\n".join(lines) + "\n"
