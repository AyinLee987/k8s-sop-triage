"""Draw the observed timing boundary and paired R208 actions without imputing missing reads."""

import argparse
from xml.etree import ElementTree as et

from scripts import history_payment_score as score
from scripts.history_form_plot import INK, LINE, MUTED, RUST, TEAL

FILE = score.DOC.with_suffix(".svg")
PALE = "#f1f5f8"
BLUE = "#254b83"
BROWN = "#80500e"
STYLES = {
    "keep": ("保留", TEAL, "#e3f4ef"),
    "withdraw": ("撤回", RUST, "#ffebe2"),
    "verify": ("待核", BROWN, "#fff1cf"),
    "invalid": ("未交卷", MUTED, PALE),
    "absent": ("未运行", MUTED, PALE),
}


def lookup(key, rows, n):
    if key not in rows:
        return "absent"
    marks = rows[key]["marks"]
    return marks[n - 1][0] if marks is not None else "invalid"


def chart(data):
    use, actions = score.evaluate(data)
    valid = use.get("valid", 0)
    rows = data["results"]
    idx = {tuple(v): k for k, v in score.t.plan().items()}
    svg = et.Element(
        "svg",
        xmlns="http://www.w3.org/2000/svg",
        role="img",
        width="1120",
        height="928",
        viewBox="0 0 1120 928",
        attrib={
            "aria-labelledby": "title desc",
            "font-family": "Segoe UI, Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif",
        },
    )
    title = "从报价到支付的 200 毫秒，能算给谁？"
    et.SubElement(svg, "title", id="title").text = title
    et.SubElement(
        svg, "desc", id="desc"
    ).text = "对照 FV02-r3 原稿的计时边界和三组复核。逐项列出原根因的处理建议，未运行的格子不算错。"

    def text(x, y, label, size=16, c=INK, b=False, anchor="start"):
        et.SubElement(
            svg,
            "text",
            x=str(x),
            y=str(y),
            fill=c,
            attrib={
                "text-anchor": anchor,
                "font-size": str(size),
                "font-weight": "700" if b else "400",
            },
        ).text = label

    def rect(x, y, w, h, fill, r=0):
        et.SubElement(
            svg,
            "rect",
            x=str(x),
            y=str(y),
            width=str(w),
            height=str(h),
            fill=fill,
            rx=str(r),
        )

    rect(0, 0, 1120, 928, "white")
    text(32, 47, title, 29, INK, True)
    text(1088, 46, "HolmesGPT    /    FV02-r3", 17, TEAL, True, "end")
    text(
        32,
        83,
        "原稿第 35 行排除了中间调用。若现场与 v0.10.3 发布版一致，报价后还要换算运费。",
        18,
    )
    rect(32, 106, 1056, 123, "#f4f7fa", 8)
    for i, (x, who, note) in enumerate(
        [
            (161, "运费报价完成", "有服务端日志"),
            (426, "运费换汇", "缺同单关联"),
            (691, "发起支付", "缺发送时间"),
            (956, "支付开始处理", "有服务端日志"),
        ]
    ):
        color = TEAL if i in (0, 3) else RUST
        text(x, 142, who, 20, color, True, "middle")
        text(x, 170, note, 16, MUTED, False, "middle")
        if i < 3:
            text(x + 133, 152, "→", 26, MUTED, False, "middle")
    rect(161, 192, 795, 2, TEAL)
    for x in (161, 956):
        rect(x, 182, 2, 12, TEAL)
    rect(330, 183, 460, 25, "#f4f7fa")
    text(
        560,
        201,
        "4 个间隔均能匹配日志，无法据此拆出支付网络耗时",
        16,
        INK,
        True,
        "middle",
    )
    text(32, 270, "复核器指出了哪一步？给每条根因什么建议？", 22, INK, True)
    text(
        1088,
        270,
        f"Astra high   /   有效 {valid} 次，计划 36 次",
        16,
        MUTED,
        False,
        "end",
    )
    entries = [(a, r) for a in score.t.ARMS for r in (1, 2)]
    mid = [382 + 127 * i for i in range(6)]
    for i, label in enumerate(["只有原稿与工单", "补充无序清单", "补充调用顺序"]):
        x = mid[i * 2] + 63
        text(x, 311, label, 18, BLUE, True, "middle")
        for j, rep in enumerate(("第一遍", "第二遍")):
            text(mid[i * 2 + j], 340, rep, 15, MUTED, False, "middle")
    text(32, 340, "定位与交接建议", 16, MUTED)

    def row(y, title, labels):
        text(36, y + 21, title, 16, INK)
        for x, (label, c, fill) in zip(mid, labels, strict=True):
            rect(x - 59, y, 118, 29, fill, 4)
            text(x, y + 20, label, 16, c, True, "middle")

    def result(a, r):
        state = actions[a, r]
        if state["hit"] is None:
            return STYLES[lookup(idx["FV02-r3", a, r], rows, 2)]
        if state["hit"]:
            return "精确定位", BLUE, "#dceafa"
        if any(k == "possible" and loc for _, k, loc in state["target"]):
            return "仅提可能", BROWN, "#fff1cf"
        if any(k == "timing" and loc for _, k, loc in state["target"]):
            return "只质疑证据", MUTED, PALE
        return "未命中", MUTED, PALE

    row(354, "第 35 行  ·  否定中间调用", [result(a, r) for a, r in entries])

    def action(y, s, n, label):
        row(
            y,
            f"{s}    {label}",
            [STYLES[lookup(idx[s, a, r], rows, n)] for a, r in entries],
        )

    action(388, "FV02-r3", 2, "支付网络  ·  误报")
    rect(32, 437, 1056, 1, LINE)
    text(32, 466, "题库中的真因", 17, INK, True)
    for i in range(3):
        action(480 + 33 * i, f"FL10-r{i + 1}", 1, "支付网络")
        action(586 + 33 * i, f"FV02-r{i + 1}", 1, "换汇网络")
        action(692 + 33 * i, f"FV02-r{i + 1}", 2 + (i == 2), "前端 CPU 限流")
    rect(32, 808, 1056, 1, LINE)
    text(
        32,
        841,
        "精确定位要求引用第 35 行的明确否定，并说明运费换汇发生在报价后、支付前。仅提可能指找到该句但未确定顺序。",
        16,
    )
    text(
        32,
        871,
        "待核表示需补证据。保留、待核和撤回均是模型建议，未执行。另一个非目标配送条目见逐项记录。",
        16,
        MUTED,
    )
    text(
        32,
        900,
        "同一稿件的两次复核共用证据。上方是代码顺序示意，间距不表示耗时。",
        16,
        MUTED,
    )
    et.indent(svg)
    return et.tostring(svg, encoding="unicode") + "\n"


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--check", action="store_true")
    args = p.parse_args()
    rendered = chart(score.h.get(score.DOC))
    if args.check:
        score.require(FILE.read_text(encoding="utf8") == rendered)
    else:
        with FILE.open("x", encoding="utf-8", newline="\n") as fp:
            fp.write(rendered)
