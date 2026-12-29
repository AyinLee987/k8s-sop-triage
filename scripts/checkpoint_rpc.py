"""Rebuild the R174–178 checkpoint from public measurements and decisions.

Only the registered fields are replayable. The original response text and
the prose review for a qualifying first error remain private.
"""

from collections import Counter
from pathlib import Path

from scripts import cart_limit_replay as cart
from scripts import crossed_rpc_results as rpc
from scripts import harness_session as h
from scripts import reference_scope_summary as scope
from scripts import rpc_handoff_score as handoff


def _archive(folder):
    # The anonymous tables are independently sorted. Compare distributions,
    # never assign one to an incident by its row number.
    coverage = h.get(folder / "RPC_ARCHIVE_COVERAGE.json")
    queries = h.get(folder / "V4_QUERY_OUTCOMES.json")
    tables = coverage["tables"]
    labels = []
    sizes = []
    for table in tables:
        if len(table) != 15 or any(
            replicas not in ([], [1]) or (not replicas and faults)
            for replicas, faults in table
        ):
            raise ValueError("check V4 replica coverage")
        sizes.append(sum(bool(replicas) for replicas, _ in table))
        faults = [kind for _, tags in table for kind in tags]
        if len(faults) > 1:
            raise ValueError("check V4 network cases and targets separately")
        labels.extend(faults)
    if (
        sorted(sizes) != [14] + [15] * 33
        or Counter(labels) != {1: 16, 2: 4}
        or len(queries) != len(tables)
        or any(job.keys() != {"sol", "astra"} for job in queries.values())
    ):
        raise ValueError("check V4 network case coverage")
    sessions = [rows for job in queries.values() for rows in job.values()]
    if coverage["matching_log_sets"] != len(sessions):
        raise ValueError("check V4 log and ticket correspondence")
    seen = []
    for rows in sessions:
        if any(len(r) != 11 for r in rows) or not any(
            r[1] == "endpointslices" and r[8] > 0 for r in rows
        ):
            raise ValueError("check V4 EndpointSlice receipts")
        logs = [r for r in rows if r[1] == "logs" and r[8] > 0]
        groups = {r[5] for r in logs}
        if any(r[9] != "listed" or r[10] != 1 or r[5] <= 0 for r in logs) or len(
            {(r[5], r[4]) for r in logs}
        ) != len(groups):
            raise ValueError("check V4 log replica membership")
        seen.append(len(groups))
    if sorted(seen) != sorted(sizes * 2):
        raise ValueError("check V4 log group counts")
    return (
        "[旧 V4 能否这样复查](HARNESS_TRANSFER.md#第一百七十八轮结果)？"
        f"{len(labels)} 道网络题的目标各只列了一个 Pod，{len(sessions)} 次诊断均查过 EndpointSlice，"
        "留存回执里没有结果正文。没有一道能从这些记录恢复上述两条对照。"
    )


def _independent(folder):
    items = h.get(folder / rpc.r.FILE.name)
    decisions = h.get(folder / rpc.FILE.name)
    scores = rpc.results(items, decisions)
    rows = decisions["results"]
    # Batch zero is warm-up. The replay checks the full 2x2 grid and timings.
    calls = sum(row[1] > 0 for item in items for row in item["rows"])
    hits = [scores["totals"][view]["hit"] for view in rpc.v.VIEWS]
    shift = scores["C_vs_B"]["hit"]
    unset = {
        row["index"]
        for row in rows
        if row["view"] == "B" and row["act"]["首查"] == rpc.v.UNSET
    }
    misses = [
        row["act"]
        for row in rows
        if row["view"] == "C" and row["act"]["首查"] != handoff.reference(row["index"])
    ]
    if (
        len(items) != 10
        or calls != 7680
        or hits != [2, 4, 9]
        or scores["simple_hits"]["C"] != hits[-1]
        or shift["lost"]
        or set(shift["gained"]) != unset
        or any(
            row[k]["能确认具体网络故障端"] for row in rows for k in ("read1", "read2")
        )
        or any(
            row[k]["位置"] != handoff.reference(row["index"])
            for row in rows
            if row["view"] == "C"
            for k in ("read1", "read2")
        )
        or [(a["首查"], a["次因位置"]) for a in misses]
        != [(rpc.v.BACKEND, rpc.v.RECEIVER)]
    ):
        raise ValueError("check crossed RPC decisions, abstentions and retained waits")
    ratios = "、".join(f"{n}/{len(items)}" for n in hits)
    return (
        f"[两个调用方分别访问两个副本](CROSSED_RPC.svg)，真实集群 {len(items)} 个现场共 {calls:,} 笔调用。"
        "[Sol 独立诊断](HARNESS_TRANSFER.md#第一百七十六轮诊断结果)时，只给目标结果和已有基础信号、"
        f"加逐笔两端计时、再加交叉调用与去回程计时，首查分别命中 **{ratios}**。"
        f"后 {len(unset)} 个改善全是从未定到选对，简单规则也做到 {hits[-1]}/{len(items)}。"
        "没有证据可直接确定具体网络故障端。唯一一处首查分歧中，Sol 实际保留了两处等待。"
    )


def _staged(folder):
    rows = h.get(folder / handoff.FILE.name)
    scores = handoff.summarize(rows)
    n = len(handoff.t.PRIMARY)
    hits = [s["primary"][2] for s in scores]
    if (
        n != 4
        or hits != [0, 3, 4]
        or any(
            any(s["incomplete"])
            or any(s["certain"])
            or s["citations"]
            or s["primary_unset"][1] != n
            or s["change"]["new"] != s["change"]["from_unset"]
            for s in scores
        )
        or any(row["stages"][2] != row["stages"][3] for row in rows)
    ):
        raise ValueError("check staged RPC handoffs and self-citations")
    drafts = sum(len(row["stages"]) - 1 for row in rows)
    return (
        f"[改成同一会话逐屏登记](HARNESS_TRANSFER.md#第一百七十七轮结果)，对 {n} 场单向延迟，"
        f"不给额外对照命中 {hits[0]}/{n}，给一条命中 {hits[1]}/{n}，给两条命中 {hits[2]}/{n}。"
        "两条分别是同一调用方换副本、另一调用方访问同一副本。所有改善都从未定开始。"
        f"{len(rows)} 份终稿没有回指早期错误，{drafts} 份登记稿也未找到符合预定标准的首错。"
    )


def _cart(folder):
    observed = cart.replay(h.get(folder / cart.FILE.name))
    count = sum(w["client"]["complete"] for w in observed["windows"])
    if count != 256 or not observed["eligible"] or observed["repeat"]:
        raise ValueError("check paired FL08 cart eligibility and repeat criterion")
    shifts = [p["elapsed_ns"] for p in observed["pairs"]]
    improved = sum(mid >= cart.THRESHOLD for mid, _ in shifts)
    tails = [round(p95 / 1_000_000) for _, p95 in shifts]
    if improved != 2 or (min(tails), max(tails)) != (36, 139):
        raise ValueError("check paired cart median and p95 changes")
    reviews = h.get(folder / scope.FILE.name)
    judged = scope.analyze(reviews)
    if not judged["complete"] or any(
        metric[axis]["changed"] or metric[axis]["pairs"] != len(reviews)
        for metric in judged["metrics"].values()
        for axis in ("scope", "swap", "repeat")
    ):
        raise ValueError("check paired reference scope, order and repeat decisions")
    return (
        f"[FL08 购物车的 {count} 次完整操作](CART_LIMIT.svg)中，保持推荐延迟，只提高购物车 CPU 上限，"
        f"四对的 P95 少了 {min(tails)}–{max(tails)} 毫秒。"
        f"[整次操作的中位数](HARNESS_TRANSFER.md#第一百七十四轮结果)只在 {improved}/{len(shifts)} 对"
        f"改善至少 {cart.THRESHOLD // 1_000_000} 毫秒，未达到预定的 3 对。"
        f"[另将两题共 {len(judged['by_answer'])} 份原报告交给 Astra 复核 {len(reviews)} 次]"
        "(HARNESS_TRANSFER.md#第一百七十五轮结果)，明确标准答案所指的服务、交换顺序和重复评审均没有改变判定。"
    )


def render(folder: Path) -> str:
    return "\n\n".join(fn(folder) for fn in (_archive, _independent, _staged, _cart))
