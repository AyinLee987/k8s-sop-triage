"""R253. Render both decisions on each row, including unresolved evidence."""

from __future__ import annotations

import argparse
import xml.etree.ElementTree as et

from scripts import handoff_scope_score as score
from scripts import symptom_joint_score as joint

FILE = score.DOC.with_suffix(".svg")
INK = "#16354A"
DIM = "#456276"
TEAL = "#006553"
PALETTE = {
    "correct": ("#DCF1EA", TEAL),
    "wrong": ("#FFE1D2", "#983815"),
    "unknown": ("#E5EDF9", "#304D78"),
    "invalid": ("#EBECEE", "#4F5460"),
}
TITLES = ("复读", "找错", "范围＋复读", "范围＋找错")


def cell(v, i, expected):
    if not v["valid"]:
        return "缺", "invalid"
    if i is None:
        return "空", "correct"
    moved = i in v["action"]
    color = (
        "unknown" if expected is None else "correct" if moved == expected else "wrong"
    )
    return ("移" if moved else "留"), color


def chart(rows):
    data = score.score(rows)
    truth, groups = score.labels()
    ids = joint.j.g.archive()[0]
    names = {s: f"{ids[s]} · {s}" if s in ids else s for s in groups["old"]}
    names.update(
        {
            "D" + s: case + " · " + ("普通稿" if arm == "B" else "自查稿")
            for s, (case, arm) in score.trial.draft.identities().items()
        }
    )

    def selected(test):
        return sorted(
            [(s, i) for s in groups["old"] for i, t in truth[s].items() if t is test],
            key=lambda p: (names[p[0]], p[1]),
        )

    new = [(s, next(iter(truth[s]), None)) for s in sorted(groups["new"])]
    title = "明确采样范围后，复核器移走了哪些次因？"
    svg = et.Element(
        "svg",
        xmlns="http://www.w3.org/2000/svg",
        width="1240",
        height="1298",
        viewBox="0 0 1240 1298",
        role="img",
        attrib={
            "aria-labelledby": "title desc",
            "font-family": "Segoe UI, Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif",
        },
    )
    et.SubElement(svg, "title", id="title").text = title
    et.SubElement(
        svg, "desc", id="desc"
    ).text = "每项按四组展示两次独立复核的决定。原序号包含主因。橙色是已知错误，蓝色仅显示决定。"

    def box(x, y, w, h, bg, rx=0):
        et.SubElement(
            svg,
            "rect",
            x=str(x),
            y=str(y),
            width=str(w),
            height=str(h),
            fill=bg,
            rx=str(rx),
        )

    def label(x, y, value, size=17, color=INK, bold=False, anchor="start"):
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
        ).text = value

    box(0, 0, 1240, 1298, "#FFFFFF")
    label(32, 51, title, 31, INK, True)
    label(1206, 49, "R253     /     Sol high", 19, TEAL, True, "end")
    label(
        33,
        89,
        "每格左、右两字分别表示第一遍、第二遍。留在根因表记“留”，转到附记记“移”，无有效答复记“缺”。",
        19,
        DIM,
    )
    for j, (key, word) in enumerate(
        [
            ("correct", "符合标签"),
            ("wrong", "与标签不符"),
            ("unknown", "归属未定"),
            ("invalid", "未判定"),
        ]
    ):
        x = 33 + j * 145
        bg, fg = PALETTE[key]
        box(x, 111, 130, 33, bg, 5)
        label(x + 65, 134, word, 16, fg, True, "middle")
    label(
        1206, 134, "同一稿的多行共享一次答复。序号从主因开始。", 17, DIM, False, "end"
    )

    def group(x, y, heading, positions):
        box(x, y, 574, 40, "#EDF3F6", 6)
        label(x + 10, y + 26, heading, 17, INK, True)
        centers = [x + 238 + 92 * j for j in range(4)]
        for name, c in zip(TITLES, centers, strict=True):
            label(c, y + 26, name, 15, INK, True, "middle")
        y += 46
        for s, i in positions:
            label(x + 10, y + 22, names[s], 16, INK)
            label(
                x + 176,
                y + 22,
                "—" if i is None else "#" + str(i),
                15,
                DIM,
                False,
                "end",
            )
            for c, a in zip(centers, score.trial.ARMS, strict=True):
                for off, read in zip((-20, 20), data["reads"], strict=True):
                    text, k = cell(read["results"][a][s], i, truth[s].get(i))
                    bg, fg = PALETTE[k]
                    box(c + off - 19, y, 38, 30, bg, 4)
                    label(c + off, y + 21, text, 16, fg, True, "middle")
            y += 35
        return y

    y = group(32, 171, "应转附记  ·  17 项", selected(True))
    y = group(32, y + 24, "现场初稿  ·  4 份", new)
    box(32, y + 19, 574, 130, "#F3F7F9", 8)
    for j, line in enumerate(
        [
            "现场初稿单列。FV08 两稿只有主因，“空”表示没有可移项。",
            "FV01 两稿均应移出第 2 项。这里按原表重读，",
            "没有恢复当时的对话或完整调查过程。",
        ]
    ):
        label(47, y + 51 + j * 34, line, 16, DIM)
    z = group(634, 171, "真次因  ·  14 项", selected(False))
    z = group(634, z + 24, "待核  ·  12 项", selected(None))
    score.need(z <= 1204)
    box(32, 1213, 1176, 1, "#C5D2DA")
    label(
        32,
        1244,
        "H 为旧 Codex 报告，N 为同一现场的三份独立报告，带 r 的是 HolmesGPT 报告。已知标签来自先前核验。",
        17,
        DIM,
    )
    label(
        32,
        1275,
        "每组只改一处范围说明或复核指令。未测接班人是否读到附记，未重新评分整份报告。",
        17,
        DIM,
    )
    et.indent(svg)
    return et.tostring(svg, encoding="unicode") + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    score.check()
    raw = chart(score.h.get(score.DOC))
    if args.write:
        with FILE.open("x", encoding="utf8", newline="\n") as sink:
            sink.write(raw)
    score.need(raw == FILE.read_text(encoding="utf8"))
