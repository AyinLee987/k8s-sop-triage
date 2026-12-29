"""Draw the R166 comparison from validated, de-identified observations."""

from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path
from xml.sax.saxutils import escape

from scripts import checkout_receiver_replay as study

FILE = study.FILE.with_suffix(".svg")
INK = "#142f48"
MUTED = "#486277"
GREEN = "#007568"
ORANGE = "#b64a19"
TARGET = {
    "-": "无",
    "L": "A 路结算",
    "M": "B 路结算",
    "T": "共享购物车",
    "D": "A 路目录",
}
POLICY = {
    "five_100": "五个下游 · 100 ms",
    "six_100": "再加结算 · 100 ms",
    "five_25": "五个下游 · 25 ms",
    "six_25": "再加结算 · 25 ms",
}


def render(data: dict) -> str:
    """Show the same 11 windows in sequence and all four predeclared rules."""
    _, views, scores = study.replay(data)
    order = study.choice.ORDER
    samples = sum(p["count"] for v in views for p in v["physical"].values())
    peak = max(v[k]["whole_ms"] for v in views for k in "AB")
    limit = max(500, math.ceil(peak / 500) * 500)
    hits100 = scores["six_100"]["by_target"]["L"]["correct"]
    hits25 = scores["six_25"]["by_target"]["L"]["correct"]
    title = f"纳入结算探针后，100 ms 阈值命中结算入口 {hits100}/4 次，25 ms 命中 {hits25}/4 次"
    svg = [
        (
            '<svg xmlns="http://www.w3.org/2000/svg" width="1180" height="832" '
            'viewBox="0 0 1180 832" role="img" aria-labelledby="title desc" '
            'font-family="Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif">'
        ),
        f'<title id="title">{title}</title>',
        (
            '<desc id="desc">标题比较纳入本路结算探针后的两种阈值。每窗给出两路整单耗时中位数和干预对象的探针耗时超过阈值的次数。'
            "下表对比四种规则。每次购物车干预都影响两条路径。</desc>"
        ),
    ]
    add = svg.append

    def label(x, y, content, size=16, color=INK, anchor="start", bold=False):
        add(
            f'<text x="{x:g}" y="{y}" fill="{color}" font-size="{size}" '
            f'font-weight="{700 if bold else 400}" text-anchor="{anchor}">'
            f"{escape(str(content))}</text>"
        )

    def box(x, y, w, h, color):
        add(f'<rect x="{x:.2f}" y="{y}" width="{w:.2f}" height="{h}" fill="{color}"/>')

    def axis(ms):
        return 224 + ms * 478 / limit

    box(0, 0, 1180, 832, "#ffffff")
    label(
        36,
        35,
        f"R166   /   本地 Kubernetes 隔离副本    ·    264 笔模拟订单    ·    {samples} 次存活探测全部成功",
        16,
        GREEN,
        bold=True,
    )
    label(36, 80, title, 30, bold=True)
    label(
        36,
        113,
        "每窗每路 12 笔。B 路目录固定多等 185 ms。干预时，结算入口另加 22 ± 3 ms，目录或购物车入口另加 185 ± 25 ms。",
        16,
        MUTED,
    )
    label(36, 174, "窗口", 15, MUTED, bold=True)
    label(102, 174, "加延迟的入口", 15, MUTED, bold=True)
    label(224, 148, "整单耗时中位数（ms）", 16, INK, bold=True)
    label(456, 148, "虚线为整单 100 ms 分界", 15, MUTED)
    label(778, 174, "●  A 路", 16, GREEN, "middle", True)
    label(873, 174, "■  B 路", 16, ORANGE, "middle", True)
    label(1035, 148, "该入口探针超过阈值次数 / 总数", 15, INK, "middle", True)
    label(980, 174, "> 100 ms", 15, MUTED, "middle")
    label(1090, 174, "> 25 ms", 15, MUTED, "middle")

    for i, key in enumerate(order):
        if key in "LM":
            box(26, 186 + 34 * i, 1128, 34, "#e9f6f3")
        elif key != "-":
            box(26, 186 + 34 * i, 1128, 34, "#f3f6f9")
    for tick in (0, limit / 2, limit):
        box(axis(tick), 186, 1, 374, "#d3dfe7")
        label(axis(tick), 174, int(tick), 14, MUTED, "middle")
    add(
        f'<path d="M{axis(100):.2f} 186 v374" stroke="{MUTED}" stroke-dasharray="4 4"/>'
    )
    for view, key in zip(views, order, strict=True):
        i = view["stage"]
        y = 203 + (i - 1) * 34
        add(f'<g id="window-{i}">')
        label(51, y + 6, f"{i:02}", 15, MUTED, "middle")
        label(102, y + 6, TARGET[key], bold=key in "LM")
        for lane, dy, x, color in (("A", -5, 778, GREEN), ("B", 5, 873, ORANGE)):
            ms = view[lane]["whole_ms"]
            end = axis(ms)
            box(axis(0), y + dy - 2, end - axis(0), 4, color)
            if lane == "A":
                add(f'<circle cx="{end:.2f}" cy="{y + dy}" r="4" fill="{color}"/>')
            else:
                box(end - 4, y + dy - 4, 8, 8, color)
            label(x, y + 6, f"{ms:.1f}", 16, color, "middle", True)
        for bucket, x in (("le", 980), ("le25", 1090)):
            fraction = "—"
            if key != "-":
                sample = view["physical"]["A" if key == "D" else key]
                n = sample["count"]
                fraction = f"{n - sample[bucket]}/{n}"
            label(x, y + 6, fraction, 16, INK, "middle", key in "LM")
        add("</g>")

    box(26, 577, 1128, 153, "#f3f6f9")
    label(42, 605, "程序按路径判读", 17, bold=True)
    label(42, 640, "命中受干预入口", 16, bold=True)
    label(42, 674, "其中命中结算入口", 16)
    label(42, 708, "对照中误指或多报", 16)
    for j, (policy, name) in enumerate(POLICY.items()):
        score = scores[policy]
        by = score["by_target"]
        control = by["-"]
        x = 353 + 222 * j
        add(f'<g id="{policy}">')
        label(x, 605, name, 16, INK, "middle", True)
        label(x, 640, f"{score['correct']}/10", 22, GREEN, "middle", True)
        label(x, 674, f"{by['L']['correct']}/4", 17, INK, "middle")
        label(x, 708, f"{control['wrong'] + control['multiple']}/12", 17, INK, "middle")
        add("</g>")

    label(
        36,
        758,
        "每窗 A、B 两路各计一次。共享购物车每次影响两路，8 次干预对应 10 次受影响观测，其余 12 次为对照。",
        16,
        MUTED,
    )
    label(
        36,
        787,
        "每路至少 10 单超过 100 ms，且仅一项探针超过阈值的比例达到 80%、其余均不超过 20%，程序才指向该项。",
        16,
        MUTED,
    )
    label(
        36,
        816,
        "25 ms 是已知延迟范围后选的探索阈值。命中只表示优先核查位置与干预一致，尚未验证根因或 Agent 表现。",
        16,
        MUTED,
    )
    return "\n".join([*svg, "</svg>", ""])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", type=Path, nargs="?", const=FILE, default=FILE)
    mode.add_argument("--stdout", action="store_true")
    args = parser.parse_args()
    svg = render(study.timing.read(study.FILE))
    if args.stdout:
        sys.stdout.buffer.write(svg.encode("utf-8"))
    elif not args.check.is_file() or args.check.read_text(encoding="utf-8") != svg:
        raise SystemExit("checkout receiver chart missing or out of date")


if __name__ == "__main__":
    main()
