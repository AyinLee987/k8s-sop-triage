"""Show medians of individual crossed RPCs and their non-overlapping segments."""

import sys
from statistics import median
from xml.etree import ElementTree as et

from scripts import crossed_rpc_replay as replay

rpc = replay.rpc
FILE = replay.FILE.with_suffix(".svg")
TITLES = {
    "healthy": "健康对照",
    "app": "转发函数内等待",
    "caller": "调用方入站延迟",
    "receiver": "服务方入站延迟",
    "joint": "服务入站 + 低配额",
}
BG = "#f6f8fc"
INK = "#172844"
SUB = "#485e79"
TEAL = "#007466"
SLOW = "#a7441b"
LINE = "#d7e1ec"
W = 1240
H = 1140
ROW = 79
FASTBG = "#e0f2ef"
SLOWBG = "#fae8d8"


def parts(data, focus):
    points = [r for r in data["rows"] if r[0] == focus and r[1]]
    rpc.require(len(points) == 192 and all(x[8] is not None for x in points))
    return [
        median(f(x) for x in points) / rpc.MS
        for f in (
            lambda x: x[8],
            lambda x: x[5] - x[6],
            lambda x: x[6],
            lambda x: x[13],
        )
    ]


def cells(edge):
    u, v = edge
    (a,) = set("AB") - {u}
    (b,) = set("XY") - {v}
    return (u + v, u + b, a + v, a + b)


def render(data):
    audited = replay.summarize(data)
    rpc.require(audited["release"])
    for row, audit in zip(data, audited["cases"], strict=True):
        rpc.require(audit["common"] and audit["probes_sampled"])
        if not audit["eligible"]:
            rpc.require(
                rpc.scene(row["index"])["kind"] == "joint"
                and not audit["coverage"]
                and audit["max_late_ns"] <= 100 * rpc.MS
                and row["queue"]["drops"] == 0
                and row["queue"]["packets"] > 0
            )
    svg = et.Element(
        "svg",
        xmlns="http://www.w3.org/2000/svg",
        width=str(W),
        height=str(H),
        viewBox=f"0 0 {W} {H}",
        role="img",
    )
    et.SubElement(
        svg, "title"
    ).text = "两条业务路径下，四组调用的耗时分布及目标调用的分段计时"
    et.SubElement(
        svg, "desc"
    ).text = "每场两个调用方分别访问两个副本。每个小方阵左上角是目标。右侧显示四段独立的中位数，去程和回程含运行时与调度。"
    block = et.SubElement(
        svg,
        "g",
        {
            "font-family": "Segoe UI, Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif"
        },
    )

    def box(x, y, w, h, color, r=0, border=None):
        attr = {
            "x": str(x),
            "y": str(y),
            "width": str(w),
            "height": str(h),
            "fill": color,
            "rx": str(r),
        }
        if border:
            attr.update({"stroke": border, "stroke-width": "2"})
        return et.SubElement(block, "rect", attr)

    def label(x, y, value, size=16, color=INK, bold=False, align="start"):
        attr = {
            "x": str(x),
            "y": str(y),
            "font-size": str(size),
            "font-weight": "700" if bold else "400",
            "fill": color,
            "text-anchor": align,
        }
        et.SubElement(block, "text", attr).text = str(value)

    box(0, 0, W, H, BG)
    box(34, 31, 5, 67, TEAL, 2)
    label(55, 55, "调用耗时接近，等待发生在哪一段？", 29, INK, True)
    label(
        55,
        92,
        "2 个调用方 × 2 个服务副本　 /　 10 场独立采集　 /　 每条路径每场 192 笔　 /　 中位数，毫秒",
        17,
        SUB,
    )
    label(42, 140, "业务与干预", 17, INK, True)
    label(318, 140, "四组全程", 17, INK, True, "middle")
    label(318, 166, "行按调用方，列按副本", 14, SUB, False, "middle")
    label(462, 140, "目标全程", 17, INK, True, "middle")
    label(462, 166, "方阵左上", 14, SUB, False, "middle")
    for pos, title in enumerate(("去程", "转发扣除回环", "原业务回环", "回程")):
        x = 536 + pos * 168
        label(x + 75, 140, title, 17, INK, True, "middle")
        for z, val in ((0, 0), (50, 100), (100, 200), (150, 300)):
            label(x + z, 166, val, 12, SUB, False, "middle")

    stats = audited["cases"]
    seq = ("healthy", "app", "caller", "receiver", "joint")
    for j, business in enumerate(("currency", "catalog")):
        offset = 180 + j * (5 * ROW + 38)
        box(28, offset, 1184, 5 * ROW + 31, "#ffffff", 10)
        name = "换汇    Convert" if not j else "商品目录    ListProducts"
        label(45, offset + 24, name, 16, TEAL, True)
        for idx, kind in enumerate(seq):
            (i,) = [
                q
                for q in range(1, 11)
                if rpc.scene(q)["kind"] == kind and rpc.scene(q)["path"] == business
            ]
            record, summary = data[i - 1], stats[i - 1]
            focus = summary["target"]
            top = offset + 33 + idx * ROW
            box(44, top, 1150, 1, LINE)
            label(45, top + 45, TITLES[kind], 16, INK, True)
            if not summary["coverage"]:
                label(45, top + 66, "超出匹配范围，单列", 13, SLOW, True)
            for n, edge in enumerate(cells(focus)):
                raw = summary["metrics"][edge]["rpc"][0]
                ms = raw / rpc.MS
                color, bg = (
                    (SLOW, SLOWBG)
                    if ms >= 100
                    else (TEAL, FASTBG)
                    if ms < 50
                    else (SUB, BG)
                )
                x = 246 + (n % 2) * 74
                y = top + 9 + (n // 2) * 32
                box(x, y, 70, 28, bg, 4, INK if not n else None)
                label(x + 35, y + 20, f"{ms:.1f}", 15, color, True, "middle")
                if not n:
                    label(462, top + 46, f"{ms:.1f}", 20, INK, True, "middle")
            for n, val in enumerate(parts(record, focus)):
                rpc.require(0 <= val <= 300)
                x = 536 + n * 168
                y = top + 43
                box(x, y, 150, 9, "#e8eef6", 3)
                box(x, y, round(150 * val / 300, 3), 9, SLOW if val >= 100 else TEAL, 3)
                label(
                    x,
                    y - 9,
                    "<0.1" if val < 0.1 else f"{val:.1f}",
                    16,
                    SLOW if val >= 100 else INK,
                    val >= 100,
                )
    label(
        42,
        1075,
        "每段先逐笔计算再取中位数，各段中位数不可相加。去、回程取序列化回调至对端反序列化回调，包含调度和传输。",
        15,
        SUB,
    )
    label(
        42,
        1104,
        "橙色表示至少 100 毫秒。各场仅展示本批数据，未计预热。低配额是否影响尾部等待需另外检查回环 P95 和受限周期。",
        15,
        SUB,
    )
    return et.tostring(svg, encoding="unicode").replace("><", ">\n<") + "\n"


def main():
    chart = render(replay.h.get(replay.FILE))
    if sys.argv[1:] == ["--check"]:
        rpc.require(chart == FILE.read_text(encoding="utf8"))
    else:
        rpc.require(len(sys.argv) == 1)
        with FILE.open("x", encoding="utf8", newline="\n") as f:
            f.write(chart)


if __name__ == "__main__":
    main()
