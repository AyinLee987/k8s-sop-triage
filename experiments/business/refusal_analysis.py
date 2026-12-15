"""Replay anonymous comparison pages, then score against the private lab interventions."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from statistics import median

from triage.holmes_io import read_response
from triage.refusal_review import assess

from .refusal import ARMS, LATE, validate
from .upstream import REVISION

EXPECTED = {"G011": "other_only", "G110": "direct_recovery", "G111": "masked_by_parallel_wait"}
NAMES = {
    "other_only": "仅缩短成功单自身等待即恢复，未见长时间等待名额",
    "direct_recovery": "仅缩短拒付处理即恢复",
    "masked_by_parallel_wait": "两处都缩短才恢复，观察到长时间等待名额",
    "inconclusive": "证据不足",
}
TOOLS = {
    "short_refusal": "缩短拒付处理",
    "short_other": "缩短成功单自身等待",
    "short_both": "同时缩短",
    "slot": "核对等待处理名额的时间",
}


def _check(data):
    if (
        not isinstance(data, dict)
        or set(data) != {"version", "revision", "trials", "orders"}
        or type(data["version"]) is not int
        or data["version"] != 1
        or data["revision"] != REVISION
        or not isinstance(data["trials"], list)
        or not 1 <= len(data["trials"]) <= 25
        or type(data["orders"]) is not int
        or data["orders"] != 4 * (2 + 9 * len(data["trials"]))
    ):
        raise ValueError("invalid experiment inventory")
    for block in data["trials"]:
        if not isinstance(block, dict) or block.keys() != set(ARMS):
            raise ValueError("incomplete comparison block")
        for arm, rows in block.items():
            validate(arm, rows)


def _http(rows):
    return {"rejected_ms": rows[0]["http_ms"], "ok_ms": [r["http_ms"] for r in rows[1:]]}


def _controls(block, arm):
    x, y, z = arm[1:]
    return {
        "short_refusal": block[f"G{x}0{z}"],
        "short_other": block[f"G{x}{y}0"],
        "short_both": block[f"G{x}00"],
    }


def _reader(rows, controls):
    # The policy receives only the initial response and one requested page at a time.
    def read(key):
        if key == "slot":
            return [r["slot_us"] for r in rows[1:]]
        return _http(controls[key])

    return read


def investigate(base, read, *, budget=4):
    """One evidence history. Budget exhaustion cannot turn an uncertainty into an answer."""
    if type(budget) is not int or not 0 <= budget <= 4:
        raise ValueError("invalid comparison budget")
    history = []
    options = {}
    state = assess(base)
    for _ in range(budget):
        if not state["next"]:
            break
        (action,) = state["next"]
        if action in options or action not in TOOLS:
            raise ValueError("invalid request policy")
        observed = read(action)
        if observed is None:
            break
        if action == "slot":
            options["slot"] = True
            base = {**base, "slot_us": observed}
        else:
            options[action] = observed
        state = assess(base, **options)
        history.append({"query": action, **state})
    return history


def _scope(rows):
    """Test the actual display rule on a synthetic claim with the observed HTTP measurements.

    No probe requests are fed to historical ingestion. The card event is a test double
    for the matched pair checked against the real lab response during capture.
    """
    from triage import remediate, symptom_scope

    times = sorted(r["http_ms"] for r in rows)
    slow = sum(ms >= LATE for ms in times)
    metrics = {
        "requests": 4,
        "slow_180ms": slow,
        "share_slow": slow / 4,
        "seconds": 1,
        "http_500": 1,
        "p50_ms": times[2],
        "p90_ms": times[3],
        "p99_ms": times[3],
        "checkout_p50_ms": median(times),
        "checkout_attempts": 4,
        "checkout_failed": 1,
        "card_rejected": 1,
    }
    message = (
        "用户反馈：下单变慢，没有报错。\n" + symptom_scope.MARKER + remediate.describe(metrics, checkout=True)
    )
    claims = [
        {"role": "primary", "object": "checkoutservice"},
        {
            "role": "secondary",
            "object": "paymentservice",
            "cause": "支付拒收 visa_electron 卡种",
            "explains": "解释 1 个 HTTP 500。对下单延迟贡献为 0%",
        },
    ]
    record = {"messages": [{"role": "user", "content": message}], "result": json.dumps({"root_causes": claims})}
    record["messages"].append({"role": "assistant", "content": record["result"]})
    ref = {"call": 1, "visible_from": 2}
    trace = {
        "state": "review",
        "turns": 3,
        "events": [
            {**ref, "tool": "fetch_pod_logs", "status": "success", "service": "frontend", "boutique": True}
        ],
    }
    event = {**ref, "path": "/cart/checkout", "count": 1, "kind": "card_rejection", "span_ms": 0}
    return bool(symptom_scope.inspect(record, trace, [event])["separate"])


def compare(data):
    _check(data)
    investigations = []
    for idx, block in enumerate(data["trials"], 1):
        for arm, expected in EXPECTED.items():
            rows = block[arm]
            base, controls = _http(rows), _controls(block, arm)
            history = investigate(base, _reader(rows, controls))
            verdict = history[-1]["verdict"] if history else "inconclusive"
            # Deliberately incomplete comparator. It treats failure to restore with
            # one intervention as proof that the two symptoms are independent.
            first = history[0]["effect"] if history else "unobserved"
            shortcut = {"recovered": "direct_recovery", "still_slow": "other_only"}.get(first, "inconclusive")
            investigations.append(
                {
                    "block": idx,
                    "arm": arm,
                    "expected": expected,
                    "display_separately": _scope(rows),
                    "shortcut": shortcut,
                    "verdict": verdict,
                    "history": history,
                }
            )
    first = [r["history"][0]["verdict"] if r["history"] else "inconclusive" for r in investigations]
    return {
        "first_determined": sum(v != "inconclusive" for v in first),
        "first_wrong": sum(
            v not in ("inconclusive", r["expected"]) for v, r in zip(first, investigations, strict=True)
        ),
        "orders": data["orders"],
        "blocks": len(data["trials"]),
        "tasks": len(investigations),
        "shortcut_correct": sum(r["shortcut"] == r["expected"] for r in investigations),
        "review_correct": sum(r["verdict"] == r["expected"] for r in investigations),
        "abstained": sum(r["verdict"] == "inconclusive" for r in investigations),
        "queries": sum(len(r["history"]) for r in investigations),
        "separate": sum(r["display_separately"] for r in investigations),
        "reviews": investigations,
    }


def _markdown(data, report):
    trials = data["trials"]
    n = report["tasks"]
    lines = [
        "# 拒付与成功订单同时变慢",
        "",
        f"{len(trials)} 轮重复测量，共 {data['orders']} 笔本机模拟下单。每种对照每组各有一次拒付和三次成功。"
        "表中为中位数，单位为毫秒。等待名额指三笔成功单等待可用处理名额的时长。后三列只统计成功单。只缩短等待时间，拒付始终保留。",
        "",
        "| 条件 | 拒付 | 其余三笔 | 等待名额 | 缩短拒付后 | 缩短自身等待后 | 两处都缩短后 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for arm, label in (("G011", "独立等待"), ("G110", "共用单槽"), ("G111", "共用单槽且另有等待")):
        reject = median(block[arm][0]["http_ms"] for block in trials)
        other = median(row["http_ms"] for block in trials for row in block[arm][1:])
        slot = median(row["slot_us"] for block in trials for row in block[arm][1:]) / 1000
        changes = [
            median(row["http_ms"] for block in trials for row in _controls(block, arm)[action][1:])
            for action in ("short_refusal", "short_other", "short_both")
        ]
        cells = [f"{v:g}" for v in changes]
        if arm == "G110":
            cells[1:] = ["原本无此等待", "同仅缩短拒付"]
        lines.append(f"| {label} | {reject:g} | {other:g} | {slot:.3f} | " + " | ".join(cells) + " |")
    lines.extend(
        [
            "",
            "## 何时能下结论",
            "",
            f"给这 {n} 次观测配同一份合成的次要原因说明，原展示规则建议单列 {report['separate']} 次。"
            "单列便于分别说明两类请求，不能据此说拒付处理对其余订单的延迟贡献为零。",
            "",
            f"只看缩短拒付的对照时，能直接判定恢复的有 {report['first_determined']}/{n} 次，"
            f"已判项中有 {report['first_wrong']} 次分类错误。"
            f"若强行把未恢复都归入独立等待，只有 {report['shortcut_correct']}/{n} 次正确。",
            "",
            f"逐项核对得到 {report['review_correct']}/{n} 次正确分类，弃权 {report['abstained']} 次。"
            f"共读取 {report['queries']} 页已保存对照，无新交易。",
            "",
        ]
    )
    for arm in EXPECTED:
        item = next(r for r in report["reviews"] if r["arm"] == arm)
        steps = " → ".join(TOOLS[h["query"]] for h in item["history"])
        lines.append(f"- {steps}。{NAMES[item['verdict']]}。")
    lines.extend(
        [
            "",
            "以上路径来自第一组。快速为不超过 80 毫秒，慢为至少 180 毫秒。"
            "所有条件使用相同的三种预设机制，路径复用同一组里的对照。重复测量不增加独立机制数。"
            "分类结果只检验本实验的证据规则，未运行排障模型，也没有给历史报告改分。",
        ]
    )
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    data = read_response(args.input)
    result = compare(data)
    overview = _markdown(data, result)
    args.out.mkdir(parents=True, exist_ok=False)
    with (args.out / "review.json").open("x", encoding="utf8", newline="\n") as stream:
        json.dump(result, stream, indent=2)
        stream.write("\n")
    with (args.out / "report.md").open("x", encoding="utf8", newline="\n") as stream:
        stream.write(overview)


if __name__ == "__main__":
    main()
