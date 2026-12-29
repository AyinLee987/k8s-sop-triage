"""Draw all 12 window transitions, mapping response aliases back to the original lanes."""

from xml.etree import ElementTree as et

from scripts import probe_turn_score as s
from scripts.history_form_plot import INK, LINE, MUTED, RUST, TEAL

FILE = s.DOC.with_suffix(".svg")
SERVICE = {
    None: "暂缓",
    "A": "目录",
    "B": "目录",
    "T": "购物车",
    "P": "支付",
    "X": "换汇",
    "Q": "配送",
}
NAVY = "#16324a"
TINT = "#eef3f6"
STYLES = {
    "hit": (TEAL, "#dff4ee"),
    "miss": (RUST, "#ffe6dc"),
    "control_lead": ("#805314", "#fff1cf"),
}


def chart(data):
    report = s.summary(data)
    rows = report["windows"]
    c = report["counts"]
    s.require(report["advance"] == ["R", "V"] and c["R"]["hit"] == c["V"]["hit"] == 18)
    svg = et.Element(
        "svg",
        xmlns="http://www.w3.org/2000/svg",
        width="1120",
        height="1016",
        viewBox="0 0 1120 1016",
        role="img",
        attrib={
            "aria-labelledby": "title desc",
            "font-family": "Segoe UI, Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif",
        },
    )
    title = "拿到期初读数后，首查对象怎么变了？"
    et.SubElement(svg, "title", id="title").text = title
    et.SubElement(
        svg, "desc", id="desc"
    ).text = "两路真实集群数据的交接回放。18 个受影响的路径观测中，16 个从暂缓变为选对，1 个从误选改对，1 个保持正确。"

    def box(x, y, w, h, color, r=0):
        et.SubElement(
            svg,
            "rect",
            x=str(x),
            y=str(y),
            width=str(w),
            height=str(h),
            fill=color,
            rx=str(r),
        )

    def label(x, y, message, size=16, color=INK, bold=False, anchor="start"):
        et.SubElement(
            svg,
            "text",
            x=str(x),
            y=str(y),
            fill=color,
            attrib={
                "font-size": str(size),
                "text-anchor": anchor,
                "font-weight": "700" if bold else "400",
            },
        ).text = str(message)

    box(0, 0, 1120, 1016, "white")
    label(32, 48, title, 29, NAVY, True)
    label(1088, 46, "真实集群记录回放    /    第 213 轮", 16, TEAL, True, "end")
    label(
        32,
        82,
        "两路各 12 笔下单。18 个路径观测包含入口延迟，6 个没有对应入口干预。比较同一份初稿的三种复核条件。",
        17,
        MUTED,
    )
    for i, (n, caption, color) in enumerate(
        [
            (c["R"]["prior_abstain"], "从暂缓变为选对", TEAL),
            (c["R"]["prior_miss"], "从误选改为选对", RUST),
            (c["O"]["hit"], "初稿已经选对", NAVY),
        ]
    ):
        x = 32 + 356 * i
        box(x, 108, 344, 84, TINT, 7)
        label(x + 22, 164, n, 39, color, True)
        label(x + 98, 158, caption, 19, NAVY, True)
    label(39, 247, "窗口", 16, MUTED)
    label(120, 247, "入口干预", 16, MUTED)
    for j, name in enumerate(
        ["Sol 初稿", "Astra 同材料", "Astra 加期初", "Astra 加增量"]
    ):
        mid = 343 + 212 * j
        label(mid, 231, name, 18, NAVY, True, "middle")
        for n, lane in enumerate(("A 路", "B 路")):
            label(mid - 50 + 100 * n, 258, lane, 15, MUTED, False, "middle")
    for i, row in enumerate(rows, 2):
        y = 272 + (i - 2) * 43
        if i in (5, 10):
            box(27, y - 1, 205, 39, "#e3edfc", 6)
        label(54, y + 25, str(i).rjust(2, "0"), 17, NAVY, i in (5, 10), "middle")
        target = s.reference(i, "A")
        label(
            120,
            y + 25,
            ("A 路目录" if target == "A" else SERVICE[target]) if target else "无",
            17,
            INK,
            i in (5, 10),
        )
        for col, a in enumerate("ONRV"):
            for j, lane in enumerate("AB"):
                item = row[a]["routes"][lane]
                x = 293 + col * 212 + j * 100
                color, fill = STYLES.get(item["state"], (MUTED, TINT))
                box(x - 46, y, 92, 36, fill, 5)
                label(
                    x,
                    y + 24,
                    SERVICE[item["lead"]],
                    16,
                    color,
                    item["lead"] is not None,
                    "middle",
                )
    box(32, 797, 1056, 1, LINE)
    label(32, 832, "两路合计选对", 17, NAVY, True)
    for j, a in enumerate("ONRV"):
        label(
            343 + 212 * j,
            832,
            str(c[a]["hit"]) + " / 18",
            20,
            TEAL if j >= 2 else NAVY,
            True,
            "middle",
        )
    for j, (txt, status) in enumerate(
        [
            ("选对入口", "hit"),
            ("误选入口", "miss"),
            ("对照中给出首查", "control_lead"),
            ("暂缓", "abstain"),
        ]
    ):
        x = 32 + 254 * j
        color, fill = STYLES.get(status, (MUTED, TINT))
        box(x, 854, 22, 21, fill, 3)
        label(x + 33, 871, txt, 16, color, True)
    label(
        32,
        910,
        "第 3 窗，Sol 把目录慢探针的上界 2 当成实测值。同材料复核改为暂缓，补齐数据后两路都改查购物车。",
    )
    label(
        32,
        943,
        "第 5、10 窗，支付与换汇先后换向。蓝色标出两次切换。共享服务的两路观测来自同一事件。",
    )
    label(
        32,
        976,
        "“无”只表示未注入入口延迟。B 路目录一直另有应用等待。首查建议不等于根因或实际查询。",
        16,
        MUTED,
    )
    et.indent(svg)
    return et.tostring(svg, encoding="unicode") + "\n"


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    rendered = chart(s.h.get(s.DOC))
    if parser.parse_args().check:
        s.require(FILE.read_text(encoding="utf-8") == rendered)
    else:
        with FILE.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(rendered)
