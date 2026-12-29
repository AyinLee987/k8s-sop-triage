"""R246. Compare both blinded readings for every paired edit."""

from __future__ import annotations

import argparse
import xml.etree.ElementTree as et

from scripts import symptom_joint_score as score
from scripts.symptom_self_plot import DIM, INK, LINE, TEAL

FILE = score.DOC.with_suffix(".svg")
CASES = [
    ("H15", "Codex · 旧稿 H15"),
    ("N002", "Codex · 新稿 N002"),
    ("N003", "Codex · 新稿 N003"),
    ("N005", "Codex · 新稿 N005"),
    ("FV08-r2", "HolmesGPT · 稿 2"),
    ("FV02-r3", "HolmesGPT · 稿 3"),
    ("H22", "Codex · 旧稿 H22"),
    ("H02", "Codex · 旧稿 H02"),
    ("H17", "Codex · 旧稿 H17"),
    ("FL04-r2", "HolmesGPT · 稿 2"),
]
RESULT = {
    "joint_only": "两项一起撤才过",
    "joint_regression": "撤第二项就够了",
    "disagree": "两遍判读不一致",
    "never": "四版都未通过",
}


def cell(a, b):
    if "?" in (a, b):
        return "缺评", "#EDF4F9", DIM
    if a != b:
        return "分歧", "#FFE4D7", "#923D0B"
    if a == "1":
        return "通过", "#D8F3ED", TEAL
    return "未过", "#F1F4F6", DIM


def chart(out):
    details = out["reads"]
    ids = score.j.g.archive()[0]
    expected = {s for s, v in details.items() if len(v[0]["extra"]) == 4}
    score.need(len(expected) == len(CASES) and expected == {s for s, _ in CASES})
    title = "只撤下一条次因，能让整份报告过关吗？"
    svg = et.Element(
        "svg",
        xmlns="http://www.w3.org/2000/svg",
        width="1120",
        height="812",
        viewBox="0 0 1120 812",
        role="img",
        attrib={
            "aria-labelledby": "title description",
            "font-family": "Segoe UI, Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif",
        },
    )
    et.SubElement(svg, "title", id="title").text = title
    et.SubElement(
        svg, "desc", id="description"
    ).text = "10 份双次因报告的四种编辑对照。通过和未过均需两次评判一致。"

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

    box(0, 0, 1120, 812, "#FFFFFF")
    label(36, 51, title, 30, INK, True)
    label(1084, 49, "第 246 轮   /   V4 常规评分", 17, TEAL, True, "end")
    label(
        36,
        92,
        "84 份已见报告中，10 份列了两条次因。保留正文和证据，只把指定条目移至附记。每版单独评两遍。",
        18,
        DIM,
    )
    centers = [383, 520, 657, 794]
    label(38, 148, "题号", 17, DIM, True)
    label(134, 148, "报告来源", 17, DIM, True)
    label(890, 148, "判读", 17, DIM, True)
    for x, t in zip(
        centers, ["原稿", "只撤第 2 项", "只撤第 3 项", "两项都撤"], strict=True
    ):
        label(x, 148, t, 17, INK, True, "middle")
    box(36, 163, 1048, 1, LINE)
    for i, (s, source) in enumerate(CASES):
        y = 174 + 49 * i
        if i in (5, 6, 7):
            box(36, y - 5, 1048, 1, LINE)
        label(38, y + 26, ids.get(s, s[:4]), 18, INK, True)
        label(134, y + 26, source, 17, DIM)
        vs = details[s]
        for k, x in enumerate(centers):
            value, bg, fg = cell(*(v["success"]["bits"][k] for v in vs))
            box(x - 63, y, 126, 38, bg, 6)
            label(x, y + 26, value, 18, fg, True, "middle")
        label(890, y + 26, RESULT[score.stability(vs, "success")], 18, INK, True)
    box(36, 671, 1048, 1, LINE)
    label(
        36,
        710,
        "5 份只有联改才通过，其中 3 份来自同一场 FV08 故障。FV02 撤下真实的第 3 项后，两遍都掉分。",
        18,
        INK,
        True,
    )
    label(
        36, 749, "通过和未过均要求两遍一致。分歧指同一版一遍通过、一遍未过。", 17, DIM
    )
    label(
        36,
        781,
        "表中只改交接报告，无法据此推断服务间的因果关系或首次错误操作。",
        17,
        DIM,
    )
    et.indent(svg)
    return et.tostring(svg, encoding="unicode") + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    rendered = chart(score.check())
    if args.check:
        score.need(FILE.read_text(encoding="utf8") == rendered)
    else:
        with FILE.open("x", encoding="utf8", newline="\n") as f:
            f.write(rendered)
