"""R200. Show paired secondary moves separately from independent grading."""

import argparse
from xml.etree import ElementTree as et

from scripts import history_revision_score as score
from scripts.history_form_plot import INK, LINE, MUTED, RUST, TEAL, paired_labels

ROOT = score.ROOT
FILE = ROOT / "HISTORY_REVISIONS.svg"
OTHER = {
    ("02", 2): "首页平台回退",
    ("07", 2): "串行换汇等待",
    ("15", 2): "换汇路径等待",
    ("17", 2): "运费报价等待",
    ("21", 2): "清空购物车路径",
    ("24", 2): "清空购物车路径",
}
ARMS = ["A", "B", "C", "D", "E"]
LABELS = ["普通复核", "加编号", "再加清单理由", "再加正文提醒", "按编号直接移"]
CENTERS = [436, 581, 726, 871, 1022]


def segments(labels, old, folder):
    targets = paired_labels(score.h.get(folder / "HISTORY_SCREEN.json"))
    history = [
        (slot, score.links.REVEAL[slot][1], title) for _, _, _, slot, title in targets
    ]
    cpu = sorted(
        [
            (s, i, "购物车 CPU" if old[s][0] == "FL08" else "前端 CPU")
            for (s, i), (flag, _) in labels.items()
            if flag == "0"
        ],
        key=lambda row: old[row[0]][:2],
    )
    pending = [(s, i, title) for (s, i), title in OTHER.items()]
    score.require({(s, i) for s, i, _ in history + cpu + pending} == labels.keys())
    score.require(len(history) == 7 and len(cpu) == 6 and len(pending) == 6)
    return [
        ("已结束的影响   /   7 项", history),
        ("应保留的真实限流   /   6 项", cpu),
        ("归属待查 5 项及证据有分歧的运费等待 1 项", pending),
    ]


def cell(group, moved):
    if group == 0:
        return ("转附记", "white", TEAL) if moved else ("仍在表", RUST, "#ffe3d8")
    if group == 1:
        return ("误移", RUST, "#ffe3d8") if moved else ("保留", TEAL, "#dcf1ec")
    return ("转附记", "#754b11", "#fff0cc") if moved else ("仍在表", MUTED, "#e9eff4")


def render(data, folder=ROOT):
    labels, old, routes, _, costs = score.decode(data, folder)
    score.require(costs["edit"].get("valid") == 68)
    return draw(labels, old, routes, folder)


def draw(labels, old, routes, folder):
    title = "指出首错位置后，哪些次因真的被移出了清单？"
    svg = et.Element(
        "svg",
        xmlns="http://www.w3.org/2000/svg",
        role="img",
        width="1120",
        height="1000",
        viewBox="0 0 1120 1000",
        attrib={
            "aria-labelledby": "title description",
            "font-family": "Segoe UI, Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif",
        },
    )
    et.SubElement(svg, "title", id="title").text = title
    et.SubElement(
        svg, "desc", id="description"
    ).text = "逐项比较两遍 Sol 复核和按提醒原号转附记。最后一列只作一次。移动记录和整题评分分别核算。"

    def text(x, y, label, size=16, fill=INK, bold=False, anchor="start"):
        et.SubElement(
            svg,
            "text",
            x=str(x),
            y=str(y),
            fill=fill,
            attrib={
                "text-anchor": anchor,
                "font-size": str(size),
                "font-weight": "700" if bold else "400",
            },
        ).text = label

    def box(x, y, w, height, fill, radius=0):
        et.SubElement(
            svg,
            "rect",
            x=str(x),
            y=str(y),
            width=str(w),
            height=str(height),
            fill=fill,
            rx=str(radius),
        )

    box(0, 0, 1120, 1000, "white")
    text(28, 44, title, 27, INK, True)
    text(1092, 43, "V4    /    第 200 轮", 17, TEAL, True, "end")
    text(
        28,
        78,
        "15 份原稿有次因。每组左、右分别是 Sol 第一、二遍，最后一列由程序按 Astra 提醒转附记。",
        17,
        MUTED,
    )
    box(28, 97, 1064, 1, LINE)
    text(28, 128, "原稿", 17, INK, True)
    text(162, 128, "原表项", 17, INK, True)
    text(236, 128, "现象", 17, INK, True)
    for x, label in zip(CENTERS, LABELS, strict=True):
        text(x, 128, label, 17, INK, True, "middle")
    y = 142
    for group, (heading, rows) in enumerate(segments(labels, old, folder)):
        box(28, y, 1064, 30, "#eff5f7", 3)
        text(36, y + 21, heading, 16, MUTED, True)
        y += 36
        for s, i, title in rows:
            case, author = old[s][:2]
            text(31, y + 20, case + "  " + author.title(), 16)
            text(187, y + 20, str(i), 16, MUTED, False, "middle")
            text(222, y + 20, title, 16)
            for arm, x in zip(ARMS, CENTERS, strict=True):
                for suffix, delta in (
                    [("", 0)] if arm == "E" else [("1", -33), ("2", 33)]
                ):
                    label, ink, bg = cell(group, i in routes[s][arm + suffix])
                    width = 122 if not suffix else 62
                    box(x + delta - width // 2, y, width, 26, bg, 4)
                    text(x + delta, y + 19, label, 15, ink, True, "middle")
            y += 33
        y += 5
    score.require(y == 892)
    box(28, 900, 1064, 1, LINE)
    text(
        28,
        929,
        "只有前三稿有正文提醒。相同输入共用一次结果，FL08 的一次误移在四组都可见。",
        16,
        MUTED,
    )
    text(
        28,
        956,
        "转附记只撤回当前根因归类。待查项未判对错，旧稿对运费等待的当期影响有分歧。",
        16,
        MUTED,
    )
    text(
        28,
        982,
        "21 份没有次因的稿件保持原样。此图记录移项，不表示已修复线上故障。",
        16,
        MUTED,
    )
    et.indent(svg)
    return et.tostring(svg, encoding="unicode") + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    chart = render(score.h.get(ROOT / "HISTORY_REVISIONS.json"))
    if args.check:
        score.require(FILE.read_text(encoding="utf-8") == chart)
    else:
        with FILE.open("x", encoding="utf8", newline="\n") as fp:
            fp.write(chart)


if __name__ == "__main__":
    main()
