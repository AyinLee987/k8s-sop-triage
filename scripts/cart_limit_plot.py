"""Render every complete cart response and the registered four contrasts."""

import argparse
import math
from xml.sax.saxutils import escape

from scripts import cart_limit_replay as study

FILE = study.FILE.with_suffix(".svg")
INK = "#142c3e"
MUTED = "#486275"
GRID = "#d7e3e9"
COLOR = {"A": "#B34914", "B": "#006D66"}
MS = 1_000_000


def render(data):
    result = study.replay(data)
    study.require(result["eligible"])
    values = [r["elapsed_ns"] / MS for w in data for r in w["rows"]]
    lo = max(0, math.floor((min(values) - 8) / 50) * 50)
    hi = math.ceil((max(values) + 8) / 50) * 50
    x0, x1 = 220, 782
    y0, step = 207, 60
    title = "放宽购物车 CPU 上限后，加购到页面返回快了多少？"
    subtitle = f"FL08 隔离副本   /   推荐服务的入口延迟保持不变   /   {len(values)} 次完整操作   /   横轴单位为毫秒"
    lines = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="824" viewBox="0 0 1200 824" role="img" aria-labelledby="title desc" font-family="Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif">',
        f'<title id="title">{title}</title>',
        f'<desc id="desc">{subtitle} 每两行是一对，深竖线为中位数，空心圆为第九十五百分位。最后两列是两种上限的差值。</desc>',
    ]
    add = lines.append

    def text(x, y, msg, size=16, anchor="start", ink=INK, bold=False):
        add(
            f'<text x="{x}" y="{y}" fill="{ink}" font-size="{size}" text-anchor="{anchor}" font-weight="{700 if bold else 400}">{escape(str(msg))}</text>'
        )

    def rect(x, y, w, height, fill):
        add(f'<rect x="{x}" y="{y}" width="{w}" height="{height}" fill="{fill}"/>')

    def scale(ms):
        return round(x0 + (x1 - x0) * (ms - lo) / (hi - lo), 2)

    def dot(x, y, color, kind=False):
        if kind:
            add(
                f'<circle cx="{x}" cy="{y}" r="6.5" fill="white" stroke="{color}" stroke-width="3"/>'
            )
        else:
            add(
                f'<circle cx="{x}" cy="{y}" r="3.6" fill="{color}" fill-opacity=".63"/>'
            )

    rect(0, 0, 1200, 824, "white")
    text(34, 49, title, 30, bold=True)
    text(35, 87, subtitle, 17, ink=MUTED)
    rect(28, 108, 1144, 65, "#eaf1f4")
    for x, title in (
        (58, "对照"),
        (118, "窗口"),
        (174, "上限"),
        (846, "中位数"),
        (925, "P95"),
    ):
        text(x, 148, title, 16, "middle", bold=True)
    text(1076, 131, "提额后缩短的毫秒数", 15, "middle", bold=True)
    for x, label in ((1030, "中位数"), (1125, "P95")):
        text(x, 157, label, 15, "middle", bold=True)
    for j in (1, 3):
        rect(28, y0 - 30 + 120 * j, 1144, 120, "#f4f8fa")
    ticks = max(1, math.ceil((hi - lo) / 400)) * 50
    for val in range(lo, hi + 1, ticks):
        xx = scale(val)
        rect(xx, 174, 1, 483, GRID)
        text(xx, 150, val, 15, "middle", MUTED)
    rect(971, 109, 1, 548, GRID)
    for i, (raw, summary) in enumerate(zip(data, result["windows"], strict=True)):
        y = y0 + i * step
        color = COLOR[raw["arm"]]
        text(118, y + 6, i + 1, 17, "middle", MUTED)
        text(174, y + 6, raw["limit"], 16, "middle", color, True)
        points = sorted(r["elapsed_ns"] / MS for r in raw["rows"])
        for j, ms in enumerate(points):
            dot(scale(ms), y + ((j * 3) % 5 - 2) * 5, color)
        mid, p95 = [v / MS for v in summary["client"]["elapsed_ns"]]
        rect(scale(mid) - 1.7, y - 17, 3.4, 34, INK)
        dot(scale(p95), y, color, True)
        for xx, v in ((846, mid), (925, p95)):
            text(xx, y + 6, f"{v:.1f}", 17, "middle", ink=color)
    for i, p in enumerate(result["pairs"]):
        y = y0 + 30 + 120 * i
        text(58, y + 6, i + 1, 19, "middle", bold=True)
        for xx, v in zip((1030, 1125), p["elapsed_ns"], strict=True):
            text(xx, y + 6, f"{v / MS:+.1f}", 20, "middle", bold=True)
        rect(28, y + 60, 1144, 1, GRID)
    dot(44, 693, INK)
    text(59, 699, "一笔完整操作", 16)
    rect(220, 681, 3, 23, INK)
    text(236, 699, "中位数", 16)
    dot(346, 693, INK, True)
    text(363, 699, "P95，每窗 32 笔中的第二慢", 16)
    text(1166, 699, "差值均为 30m 减去 300m，正数表示变快。", 16, "end", MUTED)
    above = sum(p["elapsed_ns"][0] >= study.THRESHOLD for p in result["pairs"])
    verdict = "通过" if result["repeat"] else "未通过"
    rect(28, 728, 1144, 70, "#edf5f5")
    text(
        46,
        770,
        f"{above}/4 对的中位耗时至少缩短 25 毫秒，{verdict}复验门槛。",
        19,
        bold=True,
    )
    text(1154, 770, "门槛要求至少三对达标，且没有一对变慢。", 16, "end", MUTED)
    return "\n".join([*lines, "</svg>", ""])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    content = render(study.h.get(study.FILE))
    if args.check:
        study.require(content == FILE.read_text(encoding="utf8"))
    else:
        with FILE.open("x", encoding="utf8", newline="\n") as out:
            out.write(content)


if __name__ == "__main__":
    main()
