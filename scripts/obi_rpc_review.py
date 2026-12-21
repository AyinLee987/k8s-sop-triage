"""Show a fixed query or inspect an already exported Prometheus response. No network client."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from triage import obi_rpc

_SIDES = {"client": "调用端", "server": "服务端"}
_STATUS = {"ok": "OK", "non_ok": "非 OK", "unresolved": "状态未识别"}
_REASONS = {
    "missing": "计数或桶缺失",
    "misaligned": "采样点不齐",
    "single": "只有一个采样点",
    "invalid_buckets": "桶计数矛盾",
    "reset_or_conflict": "计数重置或增量矛盾",
    "gap": "采样间隔过长",
}


def render(report):
    text = [
        "# 商品目录与推荐调用复核",
        "",
        "按原始标签逐组列出。同名行可能来自不同副本或采集器，编号从导出结果第 1 条起算。",
        "时间为距查询时刻的秒数，仅计算各行首末采样之间的新增调用。",
        "",
        "| 来源序号 | 观测端 | 方法 | 状态 | 采样范围 | 调用数 | 至少 180 毫秒的调用数 |",
        "| --- | --- | --- | --- | --- | ---: | ---: |",
    ]
    for row in report["rows"]:
        ids = "、".join(map(str, sorted(row["sources"].values())))
        where = f"{row['deployment']} {_SIDES[row['side']]}"
        method = row["method"] if row["method"] != "unresolved" else "方法未识别"
        if row["state"] in _REASONS:
            data = f"{_REASONS[row['state']]} | 未知 | 未知"
        else:
            start, end = (row[k] / 1000 for k in ("start_age_ms", "end_age_ms"))
            interval = f"前 {start:.3f} 至 {end:.3f} 秒"
            count = row["calls"]
            limits = f"{row['at_least_180ms_min']}–{row['at_least_180ms_max']}" if count else "无新增样本"
            data = f"{interval} | {count} | {limits}"
        text.append(f"| {ids} | {where} | {method} | {_STATUS[row['status']]} | {data} |")
    if not report["rows"]:
        text += ["", "没有可用的原始序列。请核对采集、标签和查询时间。"]
    text += [
        "",
        (
            "先看推荐服务调用 ListProducts，再核对前端与结账服务各自的 GetProduct。"
            "调用次数不能换算成用户数。服务端可能混有其他调用方。"
        ),
        "默认桶只能确定超过 250 毫秒和超过 100 毫秒的次数。表中区间下限和上限分别取这两个值。",
        "缺行、零增量或未识别的方法均不能证明健康。若需区分调用内外的等待，请补同一请求的计时，勿相减两端分位数。",
    ]
    return "\n".join(text)


def main():
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    inputs = cli.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--query", action="store_true", help="print the instant-query expression only")
    inputs.add_argument("--stdin", action="store_true", help="read one raw JSON API response from stdin")
    inputs.add_argument("--file", type=Path, help="read one saved JSON API response")
    cli.add_argument("--at", type=int, help="explicit query time in integer Unix seconds")
    cli.add_argument("--json", action="store_true")
    args = cli.parse_args()
    if args.query:
        if args.at is not None or args.json:
            cli.error("--query prints only PromQL")
        print(obi_rpc.QUERY)
        return
    if args.at is None:
        cli.error("supply the original query time with --at")
    try:
        if args.stdin:
            data = sys.stdin.buffer.read(obi_rpc.MAX_BYTES + 1)
        else:
            if not args.file.is_file():
                raise ValueError
            with args.file.open("rb") as stream:
                data = stream.read(obi_rpc.MAX_BYTES + 1)
        report = obi_rpc.inspect(data, at=args.at)
    except (ValueError, OSError):
        cli.error("invalid or unsupported raw RPC export or query time")
    print(json.dumps(report, separators=(",", ":")) if args.json else render(report))


if __name__ == "__main__":
    main()
