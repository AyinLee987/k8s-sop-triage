"""Test when an RPC delay can be localized using only the observations revealed so far.

This is a controlled single-delay experiment. Do not transfer its assumptions to production.
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from pathlib import Path

from triage.holmes_io import read_response

from . import timing

# Containment, not the answer key, predicts which measurements should be long.
# A long client RPC outside a short measured server interval can include many kinds
# of work. Neither "network" nor a transport mechanism is an available conclusion.
PAGES = {
    "initial": ("client_total", "handler"),
    "client": ("before_rpc", "rpc", "after_rpc"),
    "server": ("service_total", "before_handler", "after_handler"),
}
SIGNALS = {
    "normal": set(),
    "client_before": {"client_total", "before_rpc"},
    "client_after": {"client_total", "after_rpc"},
    "handler": {"client_total", "rpc", "service_total", "handler"},
    "server_before": {"client_total", "rpc", "service_total", "before_handler"},
    "server_after": {"client_total", "rpc", "service_total", "after_handler"},
    "rpc_residual": {"client_total", "rpc"},
}
PLANS = {
    "initial": (),
    "client": ("client",),
    "server": ("server",),
    "client_first": ("client", "server"),
    "server_first": ("server", "client"),
}


def investigate(initial, query, plan):
    """query(page) is the only route to supplemental measurements. Never read ahead."""
    paths = list(SIGNALS)
    steps = []
    reason = "budget"
    for name in ("initial", *PLANS[plan]):
        obs = initial if name == "initial" else query(name)
        if (
            type(obs) is not dict
            or set(obs) != set(PAGES[name])
            or any(v not in ("short", "long") for v in obs.values())
        ):
            reason = "incomplete"
            steps.append({"page": name, "remaining": None})
            break
        signals = {k for k, v in obs.items() if v == "long"}
        paths = [key for key in paths if SIGNALS[key].intersection(obs) == signals]
        steps.append({"page": name, "long": sorted(signals), "remaining": paths})
        if not paths:
            reason = "inconsistent"
            break
        if len(paths) == 1:
            reason = "identified"
            break
    return {"decision": paths[0] if reason == "identified" else None, "stop": reason, "steps": steps}


def replay(root):
    tasks = root / "tasks"
    if tasks.is_symlink() or not tasks.is_dir():
        raise ValueError("missing observations")
    observed = {}
    predictions = {}
    for file in sorted(tasks.iterdir()):
        if not re.fullmatch("[a-f0-9]{32}[.]json", file.name):
            raise ValueError("invalid ticket")
        task = observed[file.stem] = read_response(file)
        if set(task) != set(PAGES):
            raise ValueError("unexpected observation pages")
        predictions[file.stem] = {plan: investigate(task["initial"], task.get, plan) for plan in PLANS}

    # Only after the last decision may we open the private controls.
    private = read_response(root / "local" / "measurements.json")
    timing.validate(private)
    if set(private) != set(observed) or any(
        timing.bands(row["sample"]) != observed[key] for key, row in private.items()
    ):
        raise ValueError("public and private measurement sets disagree")
    counts = {}
    for plan in PLANS:
        stats = Counter(correct=0, wrong=0, abstained=0, queries=0)
        for ticket, answers in predictions.items():
            answer = answers[plan]
            decision = answer["decision"]
            outcome = (
                "abstained"
                if decision is None
                else "correct"
                if decision == private[ticket]["target"]
                else "wrong"
            )
            stats[outcome] += 1
            stats["queries"] += len(answer["steps"]) - 1
        counts[plan] = dict(stats)
    return {"n": len(observed), "plans": counts, "traces": predictions}


def render(result):
    lines = [
        "# 模拟支付延迟分段核查",
        "",
        f"{result['n']} 道本地题。允许一次只在一个位置增加等待，按同一 RPC 的时长分档进行判断。",
        "只有一个相容位置时停止。单次补查可读取同侧的三个分段指标。初始观测免费。",
        "",
        "| 可查范围 | 定位与注入一致 | 定位不一致 | 暂不定位 | 实际补查次数 |",
        "|---|---:|---:|---:|---:|",
    ]
    labels = {
        "initial": "只看调用端总耗时和处理函数",
        "client": "最多补查调用端一次",
        "server": "最多补查服务端一次",
        "client_first": "先调用端，需要时再查服务端",
        "server_first": "先服务端，需要时再查调用端",
    }
    for key, row in result["plans"].items():
        lines.append(
            f"| {labels[key]} | {row['correct']} | {row['wrong']} | {row['abstained']} | {row['queries']} |"
        )
    lines += [
        "",
        "## 同一观测下仍有多少种解释",
        "",
        "下表按初始信号分组。兼容解释还包括服务端处理后等待和 RPC 未覆盖时间，两者在本轮均未注入。",
        "即使计时差全部落在未覆盖区间，传输、排队、序列化和调度也都可能参与。",
        "",
        "| 初始观测中达到 180 毫秒的区间 | 题数 | 仍相容的位置 |",
        "|---|---:|---|",
    ]
    groups = Counter()
    for trace in result["traces"].values():
        step = trace["initial"]["steps"][0]
        groups[(", ".join(step.get("long", [])) or "无", ", ".join(step["remaining"] or []) or "不确定")] += 1
    for (signals, candidates), n in sorted(groups.items()):
        lines.append(f"| {signals} | {n} | {candidates} |")
    lines += [
        "",
        "结果衡量给定观测能否区分这些条件。相同程序的重复运行不构成独立故障类型。",
        "没有调用模型、修改既有评分或证明真实事故由某一机制造成。",
        "",
    ]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    result = replay(args.run)
    args.out.mkdir(parents=True, exist_ok=False)
    (args.out / "report.md").write_text(render(result), encoding="utf8")
    (args.out / "replay.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")
    print(json.dumps(result["plans"]))


if __name__ == "__main__":
    main()
