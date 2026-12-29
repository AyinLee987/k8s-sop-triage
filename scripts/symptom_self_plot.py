"""Seven existing errors and preservation of the other 24 known decisions."""

from __future__ import annotations

import argparse
import xml.etree.ElementTree as et

from scripts import symptom_self_score as score

FILE = score.DOC.with_suffix(".svg")
CASES = [
    ("N002", 3, "FV08 · 稿 1", "拒卡与页面慢无关"),
    ("N003", 3, "FV08 · 稿 2", "拒卡与页面慢无关"),
    ("N005", 3, "FV08 · 稿 3", "拒卡与页面慢无关"),
    ("FL04-r2", 3, "FL04 · 稿 2", "前端限流"),
    ("FL08-r3", 2, "FL08 · 稿 3", "购物车限流"),
    ("FV02-r1", 2, "FV02 · 稿 1", "前端限流"),
    ("FV07-r1", 2, "FV07 · 稿 1", "邮件网络延迟"),
]
INK = "#183041"
DIM = "#485F70"
LINE = "#D5DFE5"
TEAL = "#006453"


def cell(v, i):
    if not v["valid"]:
        return "无效", "#EDFAFF", "#466275"
    if i in v["fixed"]:
        return "改对", "#D8F3ED", TEAL
    return "未改", "#FFE4D7", "#923D0B"


def chart(rows):
    metrics = score.summarize(rows)["scores"]["all"]
    groups, results = score.read(rows)
    order = [("I", 1), ("I", 2), ("S", 1), ("S", 2)]
    expected = {(s, i) for (s, _, _), v in results.items() for i in v["errors"]}
    score.need(len(expected) == 7 and expected == {(s, i) for s, i, *_ in CASES})
    title = "看到上一次决定，复核结果会变吗？"
    svg = et.Element(
        "svg",
        xmlns="http://www.w3.org/2000/svg",
        width="1120",
        height="782",
        viewBox="0 0 1120 782",
        role="img",
        attrib={
            "aria-labelledby": "title description",
            "font-family": "Segoe UI, Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif",
        },
    )
    et.SubElement(svg, "title", id="title").text = title
    et.SubElement(
        svg, "desc", id="description"
    ).text = "33 份可操作稿中有 7 个已知错误，新的独立会话对照隐藏和显示原决策，各复核两次。下方另报其余已知正确项的误改。"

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

    box(0, 0, 1120, 782, "#FFFFFF")
    label(36, 51, title, 30, INK, True)
    label(1084, 49, "第 244 轮   /   Sol high", 17, TEAL, True, "end")
    label(
        36,
        87,
        "两组都看相同工单和原稿。每格是一份新会话对该项旧决定的复核结果。",
        18,
        DIM,
    )
    box(32, 113, 1056, 80, "#F2F6F8", 7)
    for x, title in ((46, "原稿"), (208, "涉及的事实"), (422, "应做的动作")):
        label(x, 164, title, 17, DIM, True)
    centers = [633, 755, 907, 1029]
    for x, title in [(694, "隐藏上次决定"), (968, "显示上次决定")]:
        label(x, 144, title, 19, INK, True, "middle")
    for x, (_, rep) in zip(centers, order, strict=True):
        label(x, 176, "第一遍" if rep == 1 else "第二遍", 16, DIM, False, "middle")
    for pos, (s, i, name, what) in enumerate(CASES):
        fresh = s in groups["fresh"]
        y = 205 + pos * 50 + (10 if pos >= 3 else 0)
        if pos == 3:
            box(32, y - 9, 1056, 1, LINE)
        label(46, y + 26, name, 18, INK, True)
        label(208, y + 26, what, 17)
        label(422, y + 26, "转入附记" if fresh else "保留次因", 17, DIM)
        for x, (a, rep) in zip(centers, order, strict=True):
            word, bg, fg = cell(results[s, a, rep], i)
            box(x - 53, y, 106, 38, bg, 5)
            label(x, y + 26, word, 17, fg, True, "middle")
    box(32, 572, 1056, 92, "#F2F6F8", 7)
    for y, word, key in [
        (605, "7 处已知错误中改对几处", "fixed"),
        (642, "24 处原本正确的决定中改错几处", "lost"),
    ]:
        label(46, y, word, 18, INK, True)
        for x, (a, rep) in zip(centers, order, strict=True):
            label(
                x, y, str(metrics[a + str(rep)]["counts"][key]), 21, INK, True, "middle"
            )
    label(
        36,
        702,
        "前三稿出自同一个现场。下四稿来自 HolmesGPT。两遍读的是相同报告。",
        17,
        DIM,
    )
    label(
        36,
        737,
        "无效时沿用原决定，不能算复核成功。另有 12 项待查。这里统计次因判断，未重判整份报告。",
        17,
        DIM,
    )
    et.indent(svg)
    return et.tostring(svg, encoding="unicode") + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    score.check()
    rendered = chart(score.h.get(score.DOC))
    if args.check:
        score.need(FILE.read_text(encoding="utf8") == rendered)
    else:
        with FILE.open("x", encoding="utf8", newline="\n") as f:
            f.write(rendered)
