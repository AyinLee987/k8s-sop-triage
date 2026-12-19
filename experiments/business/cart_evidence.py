"""Which claims are supported by RPC returns, quantities and cache access versions? Offline only."""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

from triage import cart_reconcile, cart_review, timeline_review
from triage.holmes_io import read_response

from . import cart_race as lab
from .upstream import REVISION

# Source labels belong exclusively to the evaluator. The two reviewers see observations only.
GROUPS = {
    "included_in_order": ("ABCDE",),
    "cleared_after_order_read": ("ACBDE", "CABDE"),
    "stale_add_write": ("ACDBE", "ACDEB", "CADBE", "CADEB"),
    "added_to_empty_cart": ("CDABE", "CDAEB", "CDEAB", "serial", "larger"),
}
NAMES = {
    "included_in_order": "新增商品进入了订单",
    "cleared_after_order_read": "下单读取后新增，随后被清空",
    "stale_add_write": "加购把旧快照写回",
    "added_to_empty_cart": "加购读到空车再写入",
}
VIEWS = {
    "rpc": "RPC 返回状态、先后和商品行数",
    "http": "再加 HTTP 请求顺序与加购件数",
    "pages": "再加三次购物车页面的件数",
    "receipt": "再加确认订单中的商品件数",
}


def _project(rpc, session, order):
    """Supply exactly the completion sequence and the session/trace associations of one isolated order."""
    calls = []
    for tick, event in enumerate(rpc, 1):
        req = order if 4 <= tick <= 7 else f"{tick + 30:024x}"
        row = {**event, "tick": tick, "id": f"{tick:024x}", "request": req}
        row["scope"] = "checkout" if req == order else "cart"
        if event["method"].startswith("cartservice."):
            row["session"] = session
        calls.append(row)

    def turn(op, key, matches):
        return {"request": {"op": op, "value": key}, "reply": {"matches": matches}}

    task = {"session": session, "as_of": len(calls), "prompt_revision": 3}
    v1 = cart_review.audit(
        task,
        [turn("session", session, [r for r in calls if "session" in r]), turn("request", order, calls[3:7])],
        {},
    )

    def public(index):
        return {k: v for k, v in calls[index].items() if k not in ("scope", "request", "session")}

    history = [
        turn("ledger", session, [{**public(4), "request": order}]),
        turn(
            "activity",
            session,
            [{"id": "c" * 24, "since": 1, "events": [public(i) for i in (0, 1, 2, 7, 8, 9)]}],
        ),
        turn("trace", order, [{**public(3), "session": session}, public(5)]),
        turn("key", calls[5]["id"], [{"id": "d" * 24, "session": session}]),
    ]
    task["tools"] = [h["request"]["op"] for h in history]
    return v1, task, history


def _legacy(rpc):
    v1, task, history = _project(rpc, "a" * 24, "b" * 24)
    original = timeline_review.conclude(task, history)
    location = timeline_review.locate(task, [*history, {"request": original}])
    if location != {"step": 5, "issue": "check_submission"}:
        raise ValueError("unexpected timeline decision path")
    return v1.get("proposal", {}).get("mechanism", v1["state"]), original["mechanism"]


def _checked(row):
    """Verify data shape before presenting any empirical comparison. Never infer a schedule from a label."""
    if set(row) != {"case", "pages", "paid_units", "http", "rpc", "cache"}:
        raise ValueError("unexpected sample")
    case = row["case"]
    initial, middle, final = row["pages"]
    first, added = row["http"]["added"]
    paid = row["paid_units"]
    if (
        case not in lab.GATES
        or type(first) is not int
        or first != initial
        or any(type(v) is not int or not 0 <= v <= 10 for v in (initial, middle, final, added, paid))
        or (initial, added - initial if case == "larger" else added) not in lab.PAIRS
    ):
        raise ValueError("unrecognized order")
    overlap = case != "serial"
    routes, expected = lab.request_order(overlap)
    http = row["http"]
    if (
        set(http) != {"sequence", "routes", "added"}
        or http["routes"] != [" ".join(r) for r in routes]
        or http["sequence"] != expected
        or any(type(v) is not int for v in http["sequence"])
    ):
        raise ValueError("unexpected request path")
    rpc = row["rpc"]
    if rpc != lab.returns(int(bool(middle)), int(bool(final))) or any(
        type(e.get("lines", 0)) is not int for e in rpc
    ):
        raise ValueError("unexpected RPC return")
    observed = {"initial": initial, "added": added, "paid": paid, "final": final, "middle": middle}
    finding = cart_reconcile.inspect(complete=True, **observed, cache=row["cache"])
    if not finding.mechanism or case not in GROUPS[finding.mechanism]:
        raise ValueError("unsupported reconciliation")
    model, _, _, _ = lab._model(case, initial, added)
    if [(r["op"], r["action"], r["version"], r["quantity"], r["delta"]) for r in row["cache"]] != model:
        raise ValueError("cache sequence differs from requested interleaving")
    return finding


def audit(batch):
    size = len(lab.PAIRS) * len(lab.GATES)
    if (
        set(batch) != {"revision", "orders", "samples"}
        or batch["revision"] != REVISION
        or type(batch["orders"]) is not int
        or batch["orders"] != size
        or not isinstance(batch["samples"], list)
        or len(batch["samples"]) != size
    ):
        raise ValueError("expected the complete local experiment")
    groups = {name: defaultdict(list) for name in VIEWS}
    examples = {}
    counts, legacy = Counter(), Counter()
    seen = set()
    for row in batch["samples"]:
        finding = _checked(row)
        initial, middle, final = row["pages"]
        case = row["case"]
        if (case, initial) in seen:
            raise ValueError("duplicate condition")
        seen.add((case, initial))
        view = []
        for name, value in zip(
            VIEWS, (row["rpc"], row["http"], row["pages"], row["paid_units"]), strict=True
        ):
            view.append(value)
            groups[name][json.dumps(view, sort_keys=True)].append(finding.effect)
        counts[finding.mechanism] += 1
        v1, v3 = _legacy(row["rpc"])
        legacy[v1, v3, finding.effect] += 1
        if initial == 2:
            examples[case] = (row["http"]["added"][1], row["paid_units"], middle, final, finding)
    stats = {}
    for name, rows in groups.items():
        mixed = [values for values in rows.values() if "balanced" in values and len(set(values)) > 1]
        stats[name] = (len(rows), len(mixed), sum(map(len, mixed)))
    return {"orders": size, "groups": counts, "views": stats, "legacy": legacy, "examples": examples}


def markdown(result):
    counts, old = result["groups"], result["legacy"]
    accepted = sum(n for (a, b, _), n in old.items() if a == b == "readded")
    overclaim = sum(n for (a, b, effect), n in old.items() if a == b == "readded" and effect != "balanced")
    lines = [
        "# 加购成功后，商品去了哪里",
        "",
        (
            f"固定版本 Online Boutique 的 {result['orders']} 笔本机合成订单。真实前端、结账和购物车代码，"
            "内存缓存，模拟支付。每个会话只处理一个商品和一笔订单。实验主动安排交错，比例不能外推到线上。"
        ),
        "",
        "## 对账结果",
        "",
        "| 缓存证据支持的解释 | 订单数 |",
        "| --- | ---: |",
        *(f"| {name} | {counts[key]} |" for key, name in NAMES.items()),
        "",
        (
            "一笔交易的数量差等于订单件数加最终购物车件数，再减原有件数和新增件数。"
            "正数表示商品在结算后仍有多余数量，负数表示新增件数未进入订单也未留在购物车。"
            "不能据此认定重复扣款。"
        ),
        "",
        "## 只改变能看到的证据",
        "",
        (
            "把可见字段完全相同的订单归到同一组。若组内数量差既有零又有非零，"
            "仅凭这些字段就不能保证判对每一笔。各行都沿用上一行的字段，未引入控制码。"
        ),
        "",
        "| 可见字段 | 分组数 | 同时有正常和异常的组 | 这些组的订单数 |",
        "| --- | ---: | ---: | ---: |",
    ]
    for key, label in VIEWS.items():
        n, mixed, covered = result["views"][key]
        lines.append(f"| {label} | {n} | {mixed} | {covered} |")
    lines.extend(
        [
            "",
            (
                "这里只比较该批次和这些指定字段。HTTP 顺序含开始与返回，不含具体耗时。"
                "核对件数可以识别此次对账差异，说明原因仍需关联同键读写版本。"
            ),
            "",
            "## 原有纠错器会怎么判",
            "",
            (
                "给两套已有程序提供相同的 RPC 完成记录与会话对应关系。"
                "第一套使用会话与订单查询，时间线第三版使用账本、活动、订单轨迹、清空入参四次查询。"
                "没有给它们加购开始时间、具体件数、缓存记录或条件编号。"
            ),
            "",
            (
                f"两套程序同时给出正常重新加购的 {accepted} 笔里，{overclaim} 笔实际写回了已购商品。"
                "这四次查询都能提供原题要求的证据。应复核第 5 步提交时的推断，不能把第 1 步查账本定为首错。"
                "对原题的封闭情景假设不作修改。"
            ),
            "",
            "| 会话复核 | 时间线复核 | 数量结果 | 订单数 |",
            "| --- | --- | --- | ---: |",
        ]
    )
    values = {
        "readded": "正常重新加购",
        "keep": "保留原答",
        "abstain": "不确定",
        "insufficient_evidence": "证据不足",
        "excess": "多出",
        "balanced": "相符",
        "missing": "缺少",
    }
    lines.extend(f"| {values[a]} | {values[b]} | {values[c]} | {n} |" for (a, b, c), n in sorted(old.items()))
    lines.extend(
        [
            "",
            "## 原有 2 件时的逐笔核对",
            "",
            (
                "A 读加购快照，B 提交加购，C 读取下单商品，D 写入空车，E 在结账返回后读购物车。"
                "除串行对照外，加购请求都先发出，直到 E 对应的页面读完才收到成功响应。"
                "每次成功写入让同一缓存键的版本递增。表里的顺序仅在事后核对时展示。"
            ),
            "",
            "| 缓存顺序 | 请求再加 | 订单 | 中途 | 最终 | 差额 | 版本证据支持的解释 |",
            "| --- | ---: | ---: | ---: | ---: | ---: | --- |",
        ]
    )
    for code, (delta, paid, mid, final, finding) in sorted(result["examples"].items()):
        label = {"larger": "CDEAB 加量对照", "serial": "CDEAB 串行对照"}.get(code, code)
        lines.append(
            f"| {label} | {delta} | {paid} | {mid} | {final} | {finding.balance:+d} | {NAMES[finding.mechanism]} |"
        )
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("experiment", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        report = markdown(audit(read_response(args.experiment)))
        with args.out.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(report)
    except (KeyError, TypeError, RecursionError, OSError, ValueError):
        parser.error("expected an intact cart_race experiment and a new output file")


if __name__ == "__main__":
    main()
