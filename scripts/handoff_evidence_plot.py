"""R255. Compare counts in both directions. Missing replies are separate."""

from __future__ import annotations

import argparse
import xml.etree.ElementTree as et

from scripts import handoff_evidence_score as score

FILE = score.DOC.with_suffix(".svg")
ORDER = (
    ("F", "主动找错"),
    ("E", "补原稿证据"),
    ("G", "提醒区分证据不足与反证"),
    ("EG", "补证据并加提醒"),
    ("S", "只明确范围后复读"),
)
INK = "#173649"
GRAY = "#455D70"
DARK = "#006554"
RED = "#9F4421"


def chart(data, old):
    title = "保住真实次因的同时，移走了多少误报？"
    svg = et.Element(
        "svg",
        xmlns="http://www.w3.org/2000/svg",
        width="1160",
        height="825",
        viewBox="0 0 1160 825",
        role="img",
        attrib={
            "aria-labelledby": "title desc",
            "font-family": "Segoe UI, Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif",
        },
    )
    et.SubElement(svg, "title", id="title").text = title
    et.SubElement(
        svg, "desc", id="desc"
    ).text = "红条越短越好，绿条越长越好。按原顺序显示第一遍和第二遍结果。底行是不同批次的参考。"

    def box(x, y, w, height, bg, r=0):
        et.SubElement(
            svg,
            "rect",
            x=str(x),
            y=str(y),
            width=str(w),
            height=str(height),
            fill=bg,
            rx=str(r),
        )

    def label(x, y, text, size=17, color=INK, strong=False, anchor="start"):
        et.SubElement(
            svg,
            "text",
            x=str(x),
            y=str(y),
            fill=color,
            attrib={
                "font-size": str(size),
                "font-weight": "700" if strong else "400",
                "text-anchor": anchor,
            },
        ).text = str(text)

    box(0, 0, 1160, 825, "white")
    label(31, 49, title, 30, INK, True)
    label(1129, 49, "33 份旧稿   /   Sol high", 18, DARK, True, "end")
    label(
        32,
        89,
        "每种方法各读两遍。每份稿件可能有多条次因，另有 12 条归属未定，不计入两侧条形。",
        18,
        GRAY,
    )
    box(27, 116, 1106, 56, "#EDF3F6", 5)
    label(41, 150, "复核方式", 18, INK, True)
    label(421, 150, "误移真因  / 14", 18, RED, True, "middle")
    label(754, 150, "正确移出  / 17", 18, DARK, True, "middle")
    label(993, 150, "已知项全对", 16, INK, True, "middle")
    label(1092, 150, "缺测稿", 16, INK, True, "middle")
    for j, (a, name) in enumerate(ORDER):
        y = 188 + j * 96 + (50 if j == 4 else 0)
        source = data if a != "S" else old
        if j == 4:
            box(28, y - 50, 1104, 36, "#F1F5F7", 4)
            label(
                42, y - 26, "上批参考   ·   相同清单，提示与批次都不同", 16, GRAY, True
            )
        label(40, y + 44, name, 17, INK, True)
        for i, read in enumerate(source["reads"]):
            v = read["totals"]["old"][a]
            lost, moved = v["lost"], v["moved"]
            score.need(0 <= lost <= 14 and 0 <= moved <= 17 and v["known"][1] == 27)
            yy = y + 10 + 34 * i
            label(271, yy + 17, "一" if i == 0 else "二", 16, GRAY, False, "middle")
            box(309, yy, 252, 20, "#F9F1EC")
            box(565, yy, 306, 20, "#EAF3F1")
            box(561 - 18 * lost, yy, 18 * lost, 20, ("#AC4C25", "#D06F41")[i], 2)
            box(565, yy, 18 * moved, 20, ("#006C60", "#299380")[i], 2)
            label(553 - 18 * lost, yy + 17, lost, 17, RED, True, "end")
            label(573 + 18 * moved, yy + 17, moved, 17, DARK, True)
            label(993, yy + 17, f"{v['known'][0]} / 27", 17, INK, True, "middle")
            label(1092, yy + 17, v["invalid"], 17, GRAY, False, "middle")
        box(30, y + 80, 1100, 1, "#DAE4E8")
    label(
        32,
        751,
        "前四组都主动找错。补证据使用原稿的 evidence 字段。提醒要求避免因缺乏证明就直接撤回。",
        17,
        GRAY,
    )
    label(
        32,
        784,
        "已知项全对仅统计有标签的 27 份。缺测另列，未重新评估整题或实际转派。",
        17,
        GRAY,
    )
    et.indent(svg)
    return et.tostring(svg, encoding="unicode") + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true")
    opts = parser.parse_args()
    result = chart(score.check(), score.scoring.check())
    if opts.write:
        with FILE.open("x", encoding="utf8", newline="\n") as fp:
            fp.write(result)
    score.need(result == FILE.read_text(encoding="utf8"))
