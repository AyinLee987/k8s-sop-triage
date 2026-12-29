"""Render one counterfactual retrieval and its six registered revisions as an accessible SVG."""

import argparse
from xml.etree import ElementTree as et

from scripts import monitor_revision_score as score

FILE = score.DOC.with_suffix(".svg")
INK = "#112e44"
MUTED = "#486174"
TEAL = "#006956"
RUST = "#963c1b"
BG = "#f6f9fb"
BORDER = "#d4e1e8"


def chart(rows):
    s = score.summarize(rows)
    case, first = "FV07-r3", 17
    record = score.t.material()[case, first]
    data = record["case"]
    seen = score.choose(record, None)
    candidates = [
        (number, added, score.choose(record, number))
        for number, added, *_ in record["stats"]
    ]
    trials = {
        item["reverse"]: item["arms"]
        for item in s["cases"]
        if (item["case"], item["first"]) == (case, first)
    }
    score.need(set(trials) == {False, True} and len(candidates) == 7)
    target = data["states"][-1]
    score.need([v for v, _, r in candidates if r["exact"]] == [53])
    title = "补回第 17 次调用后，最后一次机会用在哪页？"
    svg = et.Element(
        "svg",
        xmlns="http://www.w3.org/2000/svg",
        role="img",
        width="1280",
        height="720",
        viewBox="0 0 1280 720",
        attrib={
            "aria-labelledby": "title desc",
            "font-family": "Segoe UI, Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif",
        },
    )
    et.SubElement(svg, "title", id="title").text = title
    et.SubElement(
        svg, "desc", id="desc"
    ).text = "归档调查 FV07-r3 的反事实对照。第 18 次调用没有新增可核实请求。第 53 次新增 10 条，恢复了原始两项下限。"

    def text(x, y, label, size=18, color=INK, bold=False, anchor="start"):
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
        ).text = str(label)

    def rect(x, y, w, h, fill, r=0):
        et.SubElement(
            svg,
            "rect",
            x=str(x),
            y=str(y),
            width=str(w),
            height=str(h),
            rx=str(r),
            fill=fill,
        )

    rect(0, 0, 1280, 720, "white")
    text(44, 39, "工具轨迹复核    /    FV07-r3    /    前端日志", 17, TEAL, True)
    text(44, 89, title, 35, INK, True)
    text(
        44,
        125,
        "最低缺口表示至少有多少条完成请求无法同时计入工单摘要。计数和分位数两种约束可能覆盖同一笔请求。",
        18,
        MUTED,
    )
    rect(44, 151, 358, 335, INK, 15)
    text(70, 188, "首查后已核实的请求", 19, "#d8e9f0")
    text(70, 242, seen["state"][0], 44, "white", True)
    text(174, 240, "条", 20, "white")
    rect(70, 267, 305, 1, "#48677a")
    for x, label in ((271, "计数"), (352, "分位数")):
        text(x, 300, label, 16, "#d8e9f0", False, "middle")
    for j, (label, row) in enumerate(
        [
            ("初始预览", data["states"][0]),
            ("补回第 17 次", seen["state"]),
            ("完整记录", target),
        ]
    ):
        y = 345 + j * 48
        shade = "#8ae5cf" if j == 2 else "white"
        text(70, y, label, 19, shade, j == 2)
        text(271, y, row[1], 23, shade, True, "middle")
        text(352, y, row[2], 23, shade, True, "middle")
    text(438, 177, "第二次取回的原始调用", 17, MUTED, True)
    text(741, 177, "新增核实请求数", 17, MUTED, True, "middle")
    for x, label in ((921, "计数下限"), (1025, "分位下限"), (1156, "判断")):
        text(x, 177, label, 17, MUTED, True, "middle")
    high = max(n for _, n, _ in candidates)
    for j, (num, n, value) in enumerate(candidates):
        y = 191 + 42 * j
        win = value["exact"]
        shade = TEAL if win else RUST if n == 0 else INK
        rect(425, y, 810, 39, "#dcf5ec" if win else "#fff0e8" if not n else BG, 7)
        text(451, y + 26, f"第 {num} 次", 18, shade, True)
        rect(642, y + 15, 160, 9, "#dce7ed", 4)
        if n:
            rect(642, y + 15, round(160 * n / high), 9, TEAL if win else "#6d92a6", 4)
        text(852, y + 26, f"+{n}", 18, shade, True, "end")
        for x, z in zip((921, 1025), value["state"][1:], strict=True):
            text(x, y + 26, z, 19, shade, True, "middle")
        label = "恢复两项" if win else "仍有低估" if n else "未增证据"
        text(1156, y + 26, label, 17, shade, win or not n, "middle")
    text(44, 533, "Sol high 的初选与终选", 22, INK, True)
    text(
        353, 532, "原顺序与菜单倒序各运行一次。数字是原调查中的工具调用号。", 17, MUTED
    )
    for j, (arm, name) in enumerate(
        zip("ABC", ("普通复核", "新增请求数", "新增请求数及类别"), strict=True)
    ):
        x = 44 + 404 * j
        rect(x, 553, 385, 83, BG, 10)
        text(x + 18, 585, name, 18, INK, True)
        for b, label in enumerate(("原序", "倒序")):
            item = trials[bool(b)][arm]
            score.need(not item["issue"] and item["final"]["supported"])
            color = TEAL if item["final"]["exact"] else RUST
            left, right = (item[k]["issued"] or "停" for k in ("draft", "final"))
            text(x + 18 + 182 * b, 618, f"{label}   {left} → {right}", 18, color, True)
    rect(44, 659, 1191, 1, BORDER)
    text(
        44,
        693,
        "同一份已知案例的回放。恢复的是监控范围检查的数值，尚未验证故障诊断通过率。",
        17,
        MUTED,
    )
    text(1236, 693, "第 225 轮", 16, MUTED, True, "end")
    et.indent(svg)
    return et.tostring(svg, encoding="unicode") + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    results = score.h.get(score.DOC)
    score.need(score.h.digest(results) == score.DIGEST)
    content = chart(results)
    if args.check:
        score.need(FILE.read_text(encoding="utf8") == content)
    else:
        with FILE.open("x", encoding="utf8", newline="\n") as f:
            f.write(content)
