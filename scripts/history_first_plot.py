"""R191. Show when a reviewer first locates each historical attribution."""

import argparse
from xml.etree import ElementTree as et

from scripts import history_first_score as score
from scripts.history_form_plot import INK, LINE, MUTED, TEAL, paired_labels

ROOT = score.ROOT
FILE = ROOT / "HISTORY_FIRST.svg"
HEADINGS = {
    "body": "只读正文",
    "list": "只读清单",
    "both": "一次读完",
    "split": "分开读再合并",
}
COLORS = {
    "命中": ("white", TEAL),
    "报晚": ("#734503", "#ffedbc"),
    "未报": (MUTED, "#e6edf1"),
    "偏离": ("#8e3919", "#ffe2d7"),
    "缺答": ("#674182", "#f0e6f5"),
    "不可见": ("#5d7282", "#f5f7fa"),
}


def status(run, slot, arm, alerted):
    if arm == "body" and slot not in score.ref.FIRST:
        return "不可见"
    if slot in run["missing"]:
        return "缺答"
    if slot in run["first"]:
        return "命中"
    if slot in run["late_only"]:
        return "报晚"
    return "偏离" if slot in alerted else "未报"


def render(folder=ROOT):
    """Read the public results. Disambiguate empty alerts from wrong alerts."""
    scores = score.read(folder)
    labels = paired_labels(score.h.get(folder / "HISTORY_SCREEN.json"))
    score.require({row[3] for row in labels if not row[0]} == score.ref.FIRST.keys())
    rows = score.h.get(folder / "HISTORY_FIRST.json")
    alerted = {(a, r): set() for a in HEADINGS for r in (1, 2)}
    for k, (slot, arm, rep) in score.task.design().items():
        if rows[k]["alerts"]:
            alerted[arm, rep].add(slot)
            if arm in ("body", "list"):
                alerted["split", rep].add(slot)

    title = "历史问题第一次被列为次因，复核器找对位置了吗？"
    svg = et.Element(
        "svg",
        xmlns="http://www.w3.org/2000/svg",
        role="img",
        width="1080",
        height="646",
        viewBox="0 0 1080 646",
        attrib={
            "aria-labelledby": "title description",
            "font-family": "Segoe UI, Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif",
        },
    )
    et.SubElement(svg, "title", id="title").text = title
    et.SubElement(svg, "desc", id="description").text = (
        "上三份原稿在正文首次明确称次因，下四份首次出现在清单。每种方法两列分别为第一、二遍。"
        "分开读再合并沿用前两组的同一遍结果。"
    )

    def text(x, y, label, size=17, fill=INK, bold=False, anchor="start"):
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
        return et.SubElement(
            svg,
            "rect",
            x=str(x),
            y=str(y),
            width=str(w),
            height=str(height),
            fill=fill,
            rx=str(radius),
        )

    box(0, 0, 1080, 646, "white")
    text(30, 43, title, 28, INK, True)
    text(1050, 42, "V4    /    第 191 轮", 17, TEAL, True, "end")
    text(
        30,
        76,
        "Astra high 复核 7 份目标原稿，FV08 两稿来自同一现场。分开读再合并复用前两组同一遍的结果。",
        17,
        MUTED,
    )
    box(30, 94, 1020, 1, LINE)
    text(30, 123, "原稿", 17, INK, True)
    text(151, 123, "历史异常", 17, INK, True)
    for y, section in ((153, "首次出现在正文"), (295, "首次出现在清单")):
        text(30, y, section, 16, MUTED, True)
    box(162, 289, 888, 1, LINE)
    centers = [
        184 + i * 38 + (33 if prior else 0) for i, (prior, *_) in enumerate(labels)
    ]
    for y, (_, case, author, _, event) in zip(centers, labels, strict=True):
        text(30, y + 6, case, 17, INK, True)
        text(87, y + 6, author, 16, MUTED)
        text(151, y + 6, event, 16)
    box(24, 468, 1032, 40, "#e3f3ef", 4)
    text(30, 494, "找到首次位置", 17, TEAL, True)
    text(30, 534, "第一条提醒就找对", 17)
    for j, (arm, heading) in enumerate(HEADINGS.items()):
        center = 393 + j * 188
        text(center, 123, heading, 18, INK, True, "middle")
        n = len(score.ref.FIRST) if arm == "body" else len(labels)
        for r in (1, 2):
            x = center + (-43 if r == 1 else 43)
            run = scores[arm][r - 1]
            text(x, 153, f"第{r}遍", 15, MUTED, False, "middle")
            for y, (_, case, author, slot, event) in zip(centers, labels, strict=True):
                mark = status(run, slot, arm, alerted[arm, r])
                fg, bg = COLORS[mark]
                tile = box(x - 41, y - 16, 82, 32, bg, 4)
                et.SubElement(
                    tile, "title"
                ).text = f"{case} {author}　{event}　{heading}　第{r}遍　{mark}"
                text(x, y + 6, mark, 16, fg, True, "middle")
            text(x, 495, f"{len(run['first'])}/{n}", 19, TEAL, True, "middle")
            text(x, 534, f"{len(run['top'])}/{n}", 17, INK, False, "middle")

    box(30, 550, 1020, 1, LINE)
    text(
        30,
        576,
        "命中指找到首次明确归类的位置。只找到后文或后续清单算报晚。只读正文时，清单才出现的 4 项不计分。",
        16,
        MUTED,
    )
    text(
        30,
        602,
        "未报指没有提醒，偏离指有提醒但没找对，缺答指复核未完成。第一条按原文位置排序。",
        16,
        MUTED,
    )
    text(
        30,
        628,
        "表内仅统计目标定位。额外提醒需另查，命中比例不能当作整体准确率。",
        16,
        MUTED,
    )
    et.indent(svg)
    return et.tostring(svg, encoding="unicode") + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    chart = render(ROOT)
    if args.check:
        score.require(FILE.read_text(encoding="utf8") == chart)
    else:
        with FILE.open("x", encoding="utf8", newline="\n") as fp:
            fp.write(chart)


if __name__ == "__main__":
    main()
