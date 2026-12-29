"""R173. Display the measured business tail, separate probes and added lookup value."""

from __future__ import annotations

import argparse
import sys
from xml.sax.saxutils import escape

from scripts import currency_probe_summary as summary

FILE = summary.replay.FILE.with_suffix(".svg")
INK = "#142e44"
MUTED = "#465e71"
TEAL = "#00725c"
ORANGE = "#9c4311"
BLUE = "#246492"
NAMES = {
    "stock": "常规资源",
    "quota": "低配额",
    "entry": "入口等待",
    "joint": "低配额和入口等待",
}


def ratio(x, n):
    return f"{x}/{n}" if n else "—"


def p95(ns):
    return "—" if not ns else f"{ns[0] / 1e6:.1f} 至 {ns[1] / 1e6:.1f}"


def render(data):
    return display(summary.summarize(data))


def display(result):
    groups = result["groups"]
    count = sum(x["rpc"]["n"] for x in groups.values())
    quota = groups["quota"]
    title = "换汇请求变慢时，健康检查也会慢吗？"
    subtitle = f"本地 Kubernetes 有效窗口共 {count:,} 笔换汇。业务、存活检查和独立 TCP 建连分别统计，慢指超过 25 毫秒。"
    lines = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="1160" height="795" viewBox="0 0 1160 795" role="img" aria-labelledby="title desc" font-family="Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif">',
        f'<title id="title">{title}</title>',
        f'<desc id="desc">{subtitle} 上半部分按资源设置和入口延迟分组，下半部分逐窗对比三种排序策略的首选。</desc>',
    ]
    add = lines.append

    def box(x, y, w, h, fill):
        add(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{fill}"/>')

    def text(x, y, val, size=16, ink=INK, anchor="start", bold=False):
        add(
            f'<text x="{x}" y="{y}" fill="{ink}" font-size="{size}" text-anchor="{anchor}" font-weight="{700 if bold else 400}">{escape(str(val))}</text>'
        )

    def bar(x, y, k, n):
        text(x, y, ratio(k, n), 17, INK, "middle")
        if not n:
            return
        box(x - 64, y + 9, 128, 6, "#e0e8ed")
        if k:
            box(x - 64, y + 9, 128 * k / n, 6, ORANGE if k * 5 >= n * 4 else BLUE)

    box(0, 0, 1160, 795, "white")
    text(38, 50, title, 31, INK, bold=True)
    text(40, 88, subtitle, 18, MUTED)
    box(30, 112, 1100, 44, "#e9f1f4")
    text(44, 141, "该路设置", 17, bold=True)
    for x, title in [
        (240, "有效 / 总数"),
        (380, "P95 范围（毫秒）"),
        (569, "慢换汇"),
        (726, "慢探针"),
        (880, "慢建连"),
        (1043, "限流周期"),
    ]:
        text(x, 141, title, 16, INK, "middle", True)
    for i, kind in enumerate(summary.ORDER):
        y = 189 + 53 * i
        if i % 2:
            box(30, y - 28, 1100, 53, "#f5f8fa")
        row = groups[kind]
        text(44, y, NAMES[kind], 17, bold=True)
        text(240, y, ratio(row["included"], row["scheduled"]), 17, MUTED, "middle")
        text(380, y, p95(row["p95_ns"]), 17, INK, "middle")
        bar(569, y, row["rpc_slow"], row["rpc"]["n"])
        for x, metric in [(726, "probe"), (880, "tcp")]:
            bar(x, y, row[metric]["slow25"], row[metric]["n"])
        bar(1043, y, row["hits"], row["periods"])
    text(
        40,
        409,
        f"仅低配额时，{quota['included'] * 30} 批请求中有 {quota['bursts']} 批至少一笔慢。P95 按每路每窗 240 笔计算，表内显示最小值到最大值。",
        16,
        MUTED,
    )

    policies = result["policies"]["25"]
    text(38, 459, "先查哪个入口？", 23, INK, bold=True)
    text(
        238,
        458,
        "每列一窗。仅指向受干预的一路才记命中。保留两种可能、只查 CPU 和暂缓均记为未指。",
        16,
        MUTED,
    )
    windows = sorted({(r["batch"], r["window"]) for r in result["rows"]})
    step = 703 / len(windows)
    targets = {
        (r["batch"], r["window"]): r["side"]
        for r in result["rows"]
        if r["type"] in ("entry", "joint")
    }
    for j, key in enumerate(windows):
        x = 272 + step * (j + 0.5)
        text(x, 501, f"{key[0]} · {key[1]}", 16, MUTED, "middle")
        text(x, 530, targets.get(key, "无"), 16, INK, "middle", True)
    text(47, 501, "批次 · 窗口", 16, MUTED)
    text(47, 530, "额外等待所在入口", 16, bold=True)
    text(1059, 530, "命中 / 误指次数", 16, INK, "middle", True)
    for row, (k, header) in enumerate(
        [("probe", "业务与探针"), ("cfs", "再看容器限流"), ("tcp", "再看独立建连")]
    ):
        y = 565 + 39 * row
        text(47, y, header, 17, bold=True)
        result_row = policies[k]
        for j, key in enumerate(windows):
            label, ink, fill = "缺测", MUTED, "#f2f4f6"
            if list(key) in result_row["hits"]:
                label, ink, fill = "命中", TEAL, "#dff4ec"
            elif list(key) in result_row["false"]:
                label, ink, fill = "误指", ORANGE, "#ffe6d4"
            elif list(key) in result_row["none"]:
                label, fill = "未指", "#ecf1f4"
            x = 272 + step * j
            box(x + 2, y - 23, step - 4, 35, fill)
            text(x + step / 2, y + 1, label, 15, ink, "middle", True)
        text(
            1059,
            y,
            f"{len(result_row['hits'])} / {len(result_row['false'])}",
            18,
            INK,
            "middle",
            True,
        )
    foot = [
        "每窗同时观测两路。低配额声明 25m，容器和 Pod 均实测 30m，常规为 200m。入口等待为 185 ± 25 毫秒。",
        "仅当业务 P95 超过 25 毫秒，且慢探针至少占 80%，才优先查入口。加限流信息后，遇到任何限流周期先保留两种可能。",
        "最后仅在保留两种可能时用建连排序。独立连接与业务请求分开采集，不能用相减法测服务时间。未测试 Agent 的实际动作。",
    ]
    for i, s in enumerate(foot):
        text(39, 695 + 31 * i, s, 15, MUTED)
    return "\n".join([*lines, "</svg>", ""])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--check", action="store_true")
    args = p.parse_args()
    chart = render(summary.h.get(summary.replay.FILE))
    if args.check:
        if FILE.read_text(encoding="utf8") != chart:
            raise SystemExit("outdated currency chart")
    else:
        sys.stdout.buffer.write(chart.encode("utf8"))


if __name__ == "__main__":
    main()
