"""R251. Render the bound, the threshold and its clock sensitivity."""

from __future__ import annotations

import argparse
import xml.etree.ElementTree as et

from scripts import handoff_ad_time as audit
from scripts.symptom_self_plot import DIM, INK, LINE, TEAL

FILE = audit.DOC.with_suffix(".svg")


def chart(data):
    (target,) = data["targets"]
    margin = target["observed_ms"] - 180
    audit.need(margin == 10 and data["controls"] == 223 and target["adjusted"])
    rows = [
        ("两端时钟一致", target["sensitivity"]["0"]),
        ("相差不超过 1 ms", target["sensitivity"]["1"]),
        ("用另 223 笔约束时差", target["adjusted"]),
        ("相差不超过 5 ms", target["sensitivity"]["5"]),
        ("相差不超过 10 ms", target["sensitivity"]["10"]),
    ]
    title = "190 毫秒的慢请求，能归因于广告调用吗？"
    svg = et.Element(
        "svg",
        xmlns="http://www.w3.org/2000/svg",
        width="1060",
        height="654",
        viewBox="0 0 1060 654",
        role="img",
        attrib={
            "aria-labelledby": "title description",
            "font-family": "Segoe UI, Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif",
        },
    )
    et.SubElement(svg, "title", id="title").text = title
    et.SubElement(
        svg, "desc", id="description"
    ).text = "本次 FV08 中，直接广告等待的条件上限约为 5.25 毫秒，若容许时差达到 10 毫秒则不能排除越线。"

    def box(x, y, w, height, color, radius=0):
        et.SubElement(
            svg,
            "rect",
            x=str(x),
            y=str(y),
            width=str(w),
            height=str(height),
            fill=color,
            rx=str(radius),
        )

    def label(x, y, text, size=18, color=INK, bold=False, anchor="start"):
        et.SubElement(
            svg,
            "text",
            x=str(x),
            y=str(y),
            fill=color,
            attrib={
                "font-size": str(size),
                "font-weight": "700" if bold else "400",
                "text-anchor": anchor,
            },
        ).text = text

    box(0, 0, 1060, 654, "#FFFFFF")
    label(36, 51, title, 30, INK, True)
    label(1024, 49, "FV08   /   商品页", 17, TEAL, True, "end")
    label(
        36,
        96,
        "页面用时比慢请求线多 10 毫秒。按这版代码，广告要等推荐返回后才会调用。",
        19,
        DIM,
    )
    box(36, 124, 988, 1, LINE)
    label(36, 168, "两服务的时钟条件", 17, DIM, True)
    label(279, 168, "从推荐记录到广告报错的最长间隔", 17, DIM, True)
    label(1024, 168, "单靠广告等待", 17, DIM, True, "end")
    origin, scale = 279, 42
    for i, (name, v) in enumerate(rows):
        y = 204 + 59 * i
        ms = v["ceiling_ns"] / audit.MS
        audit.need(0 < ms < 13)
        color = TEAL if v["below_excess"] else "#9E460B"
        if i == 2:
            box(28, y - 12, 1004, 54, "#F0F6F7", 5)
        label(36, y + 22, name, 18, INK, i == 2)
        box(origin, y, ms * scale, 27, color, 3)
        label(origin + ms * scale + 10, y + 21, f"{ms:.2f} ms", 17, color, True)
        label(
            1024,
            y + 22,
            "不足以越线" if v["below_excess"] else "无法排除",
            17,
            color,
            True,
            "end",
        )
    ref = origin + margin * scale
    et.SubElement(
        svg,
        "line",
        x1=str(ref),
        x2=str(ref),
        y1="182",
        y2="480",
        stroke=INK,
        attrib={"stroke-dasharray": "5 4", "stroke-width": "2"},
    )
    label(ref, 506, "超出慢请求线 10 ms", 17, INK, True, "middle")
    box(36, 531, 988, 1, LINE)
    label(
        36,
        574,
        "上限包含推荐返回和前端处理时间。5.25 ms 依赖日志完整、版本吻合和采样期间时差恒定。",
        18,
        INK,
        True,
    )
    label(
        36,
        614,
        "仅一笔慢请求。实际没有移除广告故障，无法据此量出它的真实贡献。",
        17,
        DIM,
    )
    et.indent(svg)
    return et.tostring(svg, encoding="unicode") + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    rendered = chart(audit.check())
    if args.check:
        audit.need(FILE.read_text(encoding="utf8") == rendered)
    else:
        with FILE.open("x", encoding="utf8", newline="\n") as f:
            f.write(rendered)
