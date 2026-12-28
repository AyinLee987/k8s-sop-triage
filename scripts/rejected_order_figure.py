"""Render the 36 nested intervals. Each bar is one measured order, never a sum of medians."""

import csv
import sys
from statistics import median

from scripts import rejected_order_run as run

ROWS = [
    ("quick", "无额外等待", "fast"),
    ("catalog", "查商品", "before"),
    ("freight", "运费换汇", "before"),
    ("payment", "扣款", "during"),
    ("split", "商品和扣款各 120 ms", "during"),
    ("both", "商品和扣款各 240 ms", "before"),
]
PHRASES = {"fast": "未达到", "before": "扣款前已达", "during": "扣款期间达到"}
INK = "#132d3a"
MUTED = "#496173"
START = "#11766e"
PAY = "#db7628"
TAIL = "#9fadc0"
RED = "#b1374c"


def render(rows):
    list(run.replay(rows))
    result = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="1140" height="756" viewBox="0 0 1140 756" font-family="Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif" role="img" aria-labelledby="heading desc">',
        '<title id="heading">36 笔模拟拒付中，18 笔在发起扣款前已达到慢线</title>',
        '<desc id="desc">每组六笔，三组在扣款前达到 180 毫秒，两组在调用期间达到，一组始终未达到。所有时长取自结账服务。</desc>',
        '<rect width="1140" height="756" fill="white"/>',
    ]
    out = result.append

    def label(x, y, line, size=16, color=INK, bold=False, anchor="start"):
        weight = 700 if bold else 400
        out(
            f'<text x="{x}" y="{y}" font-size="{size}" fill="{color}" font-weight="{weight}" text-anchor="{anchor}">{line}</text>'
        )

    def rect(x, y, w, h, color):
        out(f'<rect x="{x:.3f}" y="{y}" width="{w:.3f}" height="{h}" fill="{color}"/>')

    label(30, 50, "36 笔模拟拒付中，18 笔在发起扣款前已达到慢线", 30, INK, True)
    label(
        30,
        85,
        "原版结账服务  /  每行一笔，按两个 Pod 各三次排列  /  计时从 PlaceOrder 开始，到返回错误为止",
        16,
        MUTED,
    )
    for x, name, col in (
        (30, "扣款前", START),
        (163, "扣款调用", PAY),
        (313, "返回后收尾", TAIL),
    ):
        rect(x, 111, 22, 12, col)
        label(x + 32, 124, name, 16)
    label(1104, 124, "累计耗时  ·  毫秒", 16, MUTED, False, "end")
    label(30, 167, "模拟等待位置", 15, MUTED, True)
    label(842, 167, "总时长中位数", 15, MUTED, True)
    label(977, 167, "首次达到慢线", 15, MUTED, True)
    for i in range(len(ROWS)):
        if i % 2 == 0:
            rect(20, 182 + 82 * i, 1100, 82, "#f4f8fa")
    for ms in (0, 100, 180, 300, 400, 500):
        x = 235 + 1.16 * ms
        label(x, 167, str(ms), 15, RED if ms == 180 else MUTED, ms == 180, "middle")
        if ms != 180:
            rect(x, 182, 1, 492, "#d6e1e8")

    for i, (case, title, phase) in enumerate(ROWS):
        group = [r for r in rows if r["case"] == case]
        if len(group) != 6 or any(
            r["reference"] != phase or r["both_fields"] != phase for r in group
        ):
            raise ValueError("phase distribution changed")
        dy = 182 + 82 * i
        label(30, dy + 46, title, 16, INK, True)
        median_ms = median(int(r["total"]) for r in group) / 1e6
        label(930, dy + 47, f"{median_ms:.2f}", 18, INK, True, "end")
        label(977, dy + 46, PHRASES[phase], 16)
        for j, r in enumerate(group):
            values = [int(r[k]) / 1e6 for k in ("start", "duration", "total")]
            start, duration, total = values
            if total > 500:
                raise ValueError("axis too short")
            y = dy + 11 + j * 10 + (3 if j >= 3 else 0)
            out(
                f"<g><title>Pod {r['pod']} · 第 {r['trial']} 笔 · 起点 {start:.3f} ms · 调用 {duration:.3f} ms · 总时长 {total:.3f} ms</title>"
            )
            rect(235, y, start * 1.16, 7, START)
            rect(235 + start * 1.16, y, duration * 1.16, 7, PAY)
            rect(
                235 + (start + duration) * 1.16,
                y,
                (total - start - duration) * 1.16,
                7,
                TAIL,
            )
            out("</g>")
    x = 235 + 1.16 * 180
    out(f'<path d="M{x:.2f} 177 V675" stroke="white" stroke-width="5"/>')
    out(f'<path d="M{x:.2f} 177 V675" stroke="{RED}" stroke-width="2.5"/>')
    label(
        30,
        712,
        "红线为 180 毫秒。每组只在指定位置加等待，单处为 240 毫秒。小于 1 毫秒的短段可能难以看清。",
        15,
        MUTED,
    )
    label(
        30,
        737,
        "拒付相同，越线位置不同。时间线能标出何时达到阈值，无法单独证明哪个服务导致延迟。",
        15,
        MUTED,
    )
    return "\n".join([*result, "</svg>"])


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf8")
    with run.DATA.open(encoding="utf8", newline="") as f:
        print(render(list(csv.DictReader(f))))
