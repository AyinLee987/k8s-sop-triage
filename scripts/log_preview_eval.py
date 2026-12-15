"""Measure size and missing observations under alternative log previews. Offline, no model calls."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost as cost
from triage import log_preview
from triage.holmes_io import history, read_response


def _counts(lines):
    slow = 0
    signals = 0
    for line in lines:
        item = log_preview.parse(line)
        if item.get("message") == "request complete" and log_preview.latency(item) >= 180:
            slow += 1
        signals += bool(log_preview.log_signals(line))
    return slow, signals


def compare(message_body, cap, policy):
    body, footer = log_preview.split_output(message_body)
    page = log_preview.select(body, cap, policy)
    lines = body.splitlines(keepends=True)
    shown = [lines[i] for i in page.indexes]
    original_signals, visible_signals = (
        set(log_preview.log_signals(body)),
        set(log_preview.log_signals("".join(shown))),
    )
    pairs = log_preview.failed_pairs(lines)
    slow, hits = _counts(lines)
    shown_slow, shown_hits = _counts(shown)
    missing = sorted(original_signals - visible_signals)
    return {
        "original_bytes": len(message_body.encode()),
        "metadata_bytes": len(footer.encode()),
        "preview_bytes": len((page.extract(body) + footer).encode()),
        "shortened": int(len(shown) < len(lines)),
        "signal_lines": hits,
        "lost_signal_lines": hits - shown_hits,
        "slow": slow,
        "lost_slow": slow - shown_slow,
        "signal_types": len(original_signals),
        "with_signal": int(bool(original_signals)),
        "lost_signal": int(bool(missing)),
        "missing": missing,
        "pairs": len(pairs),
        "lost_pairs": len(pairs - log_preview.failed_pairs(shown)),
    }


def evaluate(src, caps):
    totals, losses = {}, []
    for path in cost.sources(src):
        data = read_response(path)
        _, rows = cost.audit(data)
        msgs = {m["tool_call_id"]: m["content"] for m in history(data) if m["role"] == "tool"}
        for row in rows:
            if row["tool"] != "fetch_pod_logs":
                continue
            call = data["tool_calls"][row["call"] - 1]
            raw = len(msgs[call["tool_call_id"]].encode())
            for cap in caps:
                for policy in log_preview.POLICIES:
                    stats = totals.setdefault((cap, policy), Counter())
                    stats.update(calls=1, message_bytes=raw, context_bytes=raw * row["uses"])
                    if not row["matched"]:
                        stats.update(untouched=1)
                        continue
                    result = compare(call["result"]["data"], cap, policy)
                    diff = result["original_bytes"] - result["preview_bytes"]
                    missing = result.pop("missing")
                    stats.update(result)
                    stats.update(bytes_removed=diff, context_removed=diff * row["uses"])
                    if missing or result["lost_pairs"] or result["lost_slow"] or result["lost_signal_lines"]:
                        losses.append(
                            {
                                "run": path.stem,
                                "call": row["call"],
                                "limit": cap,
                                "policy": policy,
                                "missing": missing,
                                "lost_pairs": result["lost_pairs"],
                                "lost_slow": result["lost_slow"],
                                "lost_signal_lines": result["lost_signal_lines"],
                            }
                        )
    return {
        "conditions": [
            {"limit": cap, "policy": policy, **counts} for (cap, policy), counts in sorted(totals.items())
        ],
        "losses": losses,
    }


def markdown(result):
    lines = [
        "# 首段日志的证据损失",
        "",
        "原始观察来自已有学习轨迹。只改变完整成功返回的正文，保留消息头、查询说明、无数据和失败返回。比例按 UTF-8 字节计算。",
        "",
        "| 目标行数 | 策略 | 缩短的调用 | 日志消息减少 | 累计携带减少 | 丢失信号的调用 | 丢失的错误请求对 | 丢失的信号行 | 丢失的慢请求行 |",
        "|---:|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in result["conditions"]:
        lines.append(
            f"| {r['limit']} | {r['policy']} | {r['shortened']}/{r['calls']} | "
            f"{r['bytes_removed'] / max(1, r['message_bytes']):.1%} | "
            f"{r['context_removed'] / max(1, r['context_bytes']):.1%} | "
            f"{r['lost_signal']}/{r['with_signal']} | {r['lost_pairs']}/{r['pairs']} | "
            f"{r['lost_signal_lines']}/{r['signal_lines']} | {r['lost_slow']}/{r['slow']} |"
        )
    lines.extend(
        [
            "",
            "guarded 先统计整个工具返回中的信号与慢请求行数，再抽样。丢失信号类别或完整错误请求对时回退到原文。前两项零损失是规则保证。另两列按原始行数衡量损失。",
            "累计携带假设后续轮数和查询完全不变。未计入回查成本，不能据此推断真实 token、费用和正确率。",
            "信号只覆盖现有复核器识别的六类日志特征。请求对要求在同一返回内同时出现同编号的错误和 5xx 完成行。",
        ]
    )
    return "\n".join(lines) + "\n"


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--source", type=Path, default=cost.DEFAULT)
    args = cli.parse_args()
    result = evaluate(args.source, (10, 20, 40))
    args.out.mkdir(exist_ok=False, parents=True)
    (args.out / "summary.json").write_bytes(json.dumps(result, indent=2).encode() + b"\n")
    (args.out / "report.md").write_bytes(markdown(result).encode())
    print(len(result["conditions"]), "offline comparisons written")


if __name__ == "__main__":
    main()
