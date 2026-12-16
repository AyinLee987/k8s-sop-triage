"""Replay one mixed-delay run, revealing bands before inspecting private timings or traces."""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from pathlib import Path

from triage.holmes_io import read_response

from . import timing
from . import timing_pairs as pairs
from . import timing_pairs_capture as capture
from . import timing_review as single


def predict(tasks):
    return _predict(tasks, lambda key, initial, query: pairs.compare(initial, query))


def _predict(tasks, policy):
    if tasks.is_symlink() or not tasks.is_dir():
        raise ValueError("missing observations")
    observed, decisions = {}, {}
    for file in sorted(tasks.iterdir()):
        if not re.fullmatch(r"[a-f0-9]{32}[.]json", file.name):
            raise ValueError("unexpected ticket")
        task = read_response(file)
        if set(task) != set(pairs.PAGES):
            raise ValueError("unexpected observation pages")
        observed[file.stem] = task
        decisions[file.stem] = policy(file.stem, task["initial"], task.get)
    if not decisions:
        raise ValueError("empty observation set")
    return observed, decisions


def verify(local, observed):
    if local.is_symlink() or not local.is_dir():
        raise ValueError("missing local controls")
    rows = read_response(local / "measurements.json")
    summary = read_response(local / "summary.json")
    trace_path = local / "otel.json"
    trace = read_response(trace_path) if "otel_sha256" in summary or trace_path.exists() else None
    matched = summary.get("protocol") == capture.MATCHED
    capture.validate(rows, matched=matched)
    # Include JSON types in comparison, since 22.0 == 22 in Python.
    if timing._digest(summary) != timing._digest(capture.summary(rows, trace, matched=matched)):
        raise ValueError("controls or protocol changed")
    if observed != {k: capture.bands(v["sample"]) for k, v in rows.items()}:
        raise ValueError("observations disagree with measured bands")
    return rows, summary, trace


def replay(run):
    result, _, _ = _replay(run)
    return result


def _replay(run):
    if run.is_symlink():
        raise ValueError("run must be a directory")
    observed, decisions = predict(run / "tasks")
    # Preserve this ordering. No policy takes the run, label, execution index,
    # raw microseconds, repeat count, or a previous ticket's answers as input.
    rows, summary, trace = verify(run / "local", observed)
    targets = {key: row["target"] for key, row in rows.items()}
    result = {
        "summary": summary,
        "groups": pairs.score(decisions, targets),
        "ambiguous": Counter(),
        "decisions": decisions,
    }
    for plans in decisions.values():
        answer = plans["client_first"]
        if answer["stop"] == "budget":
            result["ambiguous"][" / ".join(answer["steps"][-1]["remaining"])] += 1
    if trace is not None:
        result["native"] = single._native(trace, rows, summary)
    return result, rows, trace


LABELS = {
    "single_client_first": "单处规则，先调用端",
    "single_server_first": "单处规则，先服务端",
    "initial": "只看初始两项",
    "client": "最多加查调用端",
    "server": "最多加查服务端",
    "client_first": "先调用端",
    "server_first": "先服务端",
    "client_plus": "先调用端，允许补查差值",
    "server_plus": "先服务端，允许补查差值",
}


def render(result):
    summary = result["summary"]
    lines = [
        "# 同一次模拟支付里的延迟定位",
        "",
        f"{summary['conditions']} 种条件，共 {summary['tasks']} 题。包含预热、恢复和过期检查在内，共 {summary['transactions']} 笔订单。",
        "每题先给最外层耗时和处理函数耗时。每次补查只显示一页的长短档位。只有唯一解释时才定位。",
        "完整要求等待位置集合完全一致。部分表示只报出了实际位置的一部分且没有多报。正常和暂不定位分别计数。",
        "原单处规则在双处题上超出了适用范围。允许补查差值时，只有读完两页仍有歧义才查同笔 RPC 的未覆盖时间。",
    ]
    for group, title in (("all", "全部"), ("pair", "双处"), ("single", "单处"), ("normal", "正常")):
        lines += [
            "",
            "## " + title,
            "",
            "| 查询方式 | 完整 | 部分 | 错误 | 暂不定位 | 补查总数 | 其中查差值 |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
        for plan, label in LABELS.items():
            stats = result["groups"][group][plan]
            values = [stats[k] for k in ("exact", "partial", "wrong", "abstained", "queries", "residual")]
            lines.append(f"| {label} | " + " | ".join(map(str, values)) + " |")
    lines += ["", "## 两侧都查过仍然无法区分的组合", ""]
    for group, count in sorted(result["ambiguous"].items()):
        lines.append(f"- {group} 共有 {count} 题。")
    if "native" in result:
        native = result["native"]
        lines += [
            "",
            "## 商城自带追踪",
            "",
            f"核对了 {native['orders']} 笔订单和 {native['spans']} 段追踪。以下仅统计出题订单。自带追踪不参与上述定位。",
            "同一行只能说明按这些阈值分档后观测相同，原始耗时可能泄露等待次数。",
            "",
            "| 下单调用端 / 下单服务端 / 支付调用端 | 不同条件 | 题数 |",
            "|---|---:|---:|",
        ]
        for band, groups in sorted(native["patterns"].items()):
            lines.append(f"| {band} | {len(groups)} | {sum(groups.values())} |")
    lines += [
        "",
        "短为至多 80 毫秒，长为至少 180 毫秒。差值大无法断言网络故障。",
        "以上统计仅衡量受控条件和指定观测下的可区分性。未调用模型。重复订单不能当作独立故障类型。",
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
    print(json.dumps(result["groups"]["all"]))


if __name__ == "__main__":
    main()
