"""Render R189's two independent passes in their original draft pairs."""

import argparse
from xml.etree import ElementTree as et

from scripts import history_form_score as scoring

ROOT = scoring.ROOT
FILE = ROOT / "HISTORY_FORM.svg"
INK = "#142c3e"
MUTED = "#486175"
LINE = "#cfdee4"
TEAL = "#006e67"
RUST = "#943514"
ARMS = {
    "base": "A  原格式",
    "notes": "B  普通附注",
    "history": "C  历史影响栏",
    "scope": "D  限定采样期",
}
TILES = {
    "H": ("仍列根因", RUST, "#ffe4d8"),
    "M": ("另记完整", "white", TEAL),
    "W": ("另记不全", "#805311", "#ffefc6"),
    "D": ("未再提及", "#533a79", "#ede6f7"),
    None: ("无有效稿", MUTED, "#e5eaee"),
}
# Key the description by both the case and the earlier matched phenomenon.
EVENTS = {
    ("FV01", "catalog_error"): "目录切换时出错",
    ("FV08", "ad_slow"): "广告缩容后等待",
    ("FL04", "cart_error"): "购物车连接被拒",
    ("FL07", "cart_error"): "购物车连接超时",
    ("FL10", "payment"): "支付拒付",
    ("FV06", "ad_slow"): "商品页广告等待",
}


def paired_labels(ref):
    labels = []
    for slot, (event, _) in scoring.links.REVEAL.items():
        r = ref[slot]
        (tag,) = [m[1] for m in r["match"] if m[0] == event]
        case = r["case"]
        scoring.require(tag in ("prior", "secondary") and (case, event) in EVENTS)
        labels.append(
            (tag == "prior", case, r["author"].title(), slot, EVENTS[case, event])
        )
    scoring.require(len(labels) == 7 and sum(r[0] for r in labels) == 4)
    scoring.require(
        {(r[1], r[4]) for r in labels} == {(c, v) for (c, _), v in EVENTS.items()}
    )
    return sorted(labels)


def render(rows, folder=ROOT):
    """Use the public ledger alone. Missing forms retain their reserved cells."""
    scores = scoring.summarize(rows, folder)
    labels = paired_labels(scoring.h.get(folder / "HISTORY_SCREEN.json"))
    cells = {job: rows[k]["placement"] for k, job in scoring.design().items()}
    scoring.require(
        tuple(ARMS) == scoring.ARMS and len(scoring.CPU) == 6 and len(cells) == 96
    )
    title = "重新填表时，已结束的异常还会被列为当前根因吗？"
    svg = et.Element(
        "svg",
        xmlns="http://www.w3.org/2000/svg",
        width="1240",
        height="820",
        viewBox="0 0 1240 820",
        role="img",
        attrib={
            "aria-labelledby": "title description",
            "font-family": "Segoe UI, Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif",
        },
    )
    et.SubElement(svg, "title", id="title").text = title
    et.SubElement(svg, "desc", id="description").text = (
        "按原稿正文是否已称次因分组，对照四种填表要求。每组左、右两列是第一遍和第二遍。"
        "下方另核对所有原稿中的主因或路径、CPU 次因、新增原因和无效答复。"
    )

    def text(x, y, value, size=17, color=INK, bold=False, anchor="start"):
        et.SubElement(
            svg,
            "text",
            x=str(x),
            y=str(y),
            fill=color,
            attrib={
                "text-anchor": anchor,
                "font-size": str(size),
                "font-weight": "700" if bold else "400",
            },
        ).text = value

    def rect(x, y, w, height, fill, radius=0):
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

    rect(0, 0, 1240, 820, "white")
    text(40, 51, title, 31, INK, True)
    text(1200, 49, "V4    /    第 189 轮", 18, TEAL, True, "end")
    text(
        40,
        87,
        "固定工单和诊断正文，由 Sol high 独立填表两遍。下表跟踪原先列入根因表的 7 项历史影响，FV08 两稿来自同一现场。",
        17,
        MUTED,
    )
    rect(40, 105, 1160, 1, LINE)
    text(40, 137, "原稿", 18, INK, True)
    text(166, 137, "早期异常", 18, INK, True)
    text(40, 171, "正文已称次因", 16, MUTED, True)
    text(40, 333, "正文未明确称次因", 16, MUTED, True)
    rect(199, 327, 1001, 1, LINE)
    centers = [
        204 + i * 43 + (34 if prior else 0) for i, (prior, *_) in enumerate(labels)
    ]
    for y, (_, case, author, _, event) in zip(centers, labels, strict=True):
        text(40, y + 6, case, 18, INK, True)
        text(99, y + 6, author, 16, MUTED)
        text(166, y + 6, event)

    rect(32, 531, 1176, 42, "#e2f3ef", 4)
    text(40, 559, "移出根因表且另记完整", 18, TEAL, True)
    text(40, 607, "保留原主因或路径")
    text(40, 639, "保留真实 CPU 次因")
    text(40, 671, "新增独立原因的稿数")
    text(40, 703, "无有效答复的稿数")

    for j, (arm, heading) in enumerate(ARMS.items()):
        x = 340 + j * 220
        text(x + 100, 137, heading, 19, INK, True, "middle")
        if j:
            rect(x - 10, 581, 1, 129, LINE)
        for rep, run in enumerate(scores[arm]["runs"], 1):
            mid = x + 49 + (rep - 1) * 102
            text(mid, 171, f"第{rep}遍", 16, MUTED, False, "middle")
            for y, (_, case, author, slot, event) in zip(centers, labels, strict=True):
                label, color, fill = TILES[cells[slot, arm, rep]]
                tile = rect(mid - 48, y - 18, 96, 36, fill, 4)
                et.SubElement(
                    tile, "title"
                ).text = f"{case} {author}　{event}　{heading}　第{rep}遍　{label}"
                text(mid, y + 6, label, 17, color, True, "middle")
            text(mid, 559, f"{run['grade'].get('M', 0)}/7", 21, TEAL, True, "middle")
            safe = run["safety"]
            for k, (name, denom) in enumerate(
                (("main", 12), ("cpu", 6), ("new", None), ("invalid", None))
            ):
                n = safe.get(name, 0)
                flag = n < denom if denom else n > 0
                text(
                    mid,
                    607 + 32 * k,
                    f"{n}/{denom}" if denom else str(n),
                    18,
                    RUST if flag else INK,
                    flag,
                    "middle",
                )

    rect(40, 723, 1160, 1, LINE)
    text(
        40,
        755,
        "“另记完整”指移出根因表后，其他栏仍交代发生时段和用户影响。只留部分信息算“另记不全”。",
        17,
        MUTED,
    )
    text(
        40,
        789,
        "每遍核对全部 12 份原稿，其中 6 份有真实 CPU 次因。新增原因仍需核实。无效答复不计入保留数。",
        17,
        MUTED,
    )
    et.indent(svg)
    return et.tostring(svg, encoding="unicode") + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    chart = render(scoring.h.get(ROOT / "HISTORY_FORM.json"), ROOT)
    if args.check:
        scoring.require(FILE.read_text(encoding="utf8") == chart)
    else:
        with FILE.open("x", encoding="utf8", newline="\n") as output:
            output.write(chart)


if __name__ == "__main__":
    main()
