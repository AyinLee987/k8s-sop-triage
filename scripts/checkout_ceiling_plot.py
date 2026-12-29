"""Draw the R186 checkout example and pooled intervention-scope comparisons."""

import argparse
from xml.etree import ElementTree as et

from scripts import checkout_ceiling as study

FILE = study.ROOT / "CHECKOUT_CEILING.svg"
INK = "#142c3e"
MUTED = "#466175"
TEAL = "#006e67"
RUST = "#ae4718"
GRID = "#dae6ea"
METHODS = {
    "180": "仅看 ≥180 毫秒的占比",
    "250": "仅看 >250 毫秒的占比",
    "either": "两档占比任一达标",
    "median": "下单耗时中位数",
}
COLUMNS = (
    ("own", "同一路径较基线的变化", TEAL),
    ("relative", "再减去另一路径的变化", RUST),
)


def render(data):
    study.require(data.keys() == study.FILES.keys())
    for batch in data.values():
        study.require(batch["score"] == study.describe(batch["rows"]))
    rows = [r for batch in data.values() for r in batch["rows"]]
    # Each batch additionally has one baseline window used only for reference.
    orders = (len(rows) + len(data)) * 2 * study.N
    exposed = sum(len(r["target"]) for r in rows)
    controls = 2 * len(rows) - exposed
    study.require(exposed > 0)
    metrics = {
        (mode, method): study.score(rows, mode, 1, method)
        for mode, _, _ in COLUMNS
        for method in METHODS
    }
    both, one, missed = metrics["relative", "either"]["shared"]
    most = max(s["extra"] for s in metrics.values())
    ceiling = sum(batch["score"]["missed_at_ceiling"] for batch in data.values())

    (example,) = [r for r in data["169"]["rows"] if r["window"] == 3]
    old, new = example["prior"]["B"], example["now"]["B"]
    times = [x["median_ns"] / study.MS for x in (old, new)]
    study.require(
        example["target"] == "B"
        and old["180"] == new["180"] == study.N
        and times[1] > times[0]
    )
    title = f"中位数从 {times[0]:.0f} 增至 {times[1]:.0f} 毫秒，慢请求占比仍是 100%"
    svg = et.Element(
        "svg",
        xmlns="http://www.w3.org/2000/svg",
        width="1240",
        height="790",
        viewBox="0 0 1240 790",
        role="img",
        attrib={
            "aria-labelledby": "title description",
            "font-family": "Segoe UI, Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif",
        },
    )
    et.SubElement(svg, "title", id="title").text = title
    et.SubElement(svg, "desc", id="description").text = (
        f"以 180 毫秒为界时，{ceiling} 个受干预的路径观测在基线已全部超标，继续变慢后被漏掉。"
        "下图比较同路变化和扣除另一路变化对受干预路径的识别。"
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

    def rect(x, y, width, height, color):
        et.SubElement(
            svg,
            "rect",
            x=str(x),
            y=str(y),
            width=str(width),
            height=str(height),
            fill=color,
        )

    def bar(x, y, length, part, total, color):
        rect(x, y - 8, length, 16, GRID)
        rect(x, y - 8, round(length * part / total, 3), 16, color)

    rect(0, 0, 1240, 790, "white")
    text(40, 52, title, 32, INK, True)
    text(1200, 50, "监控规则复算", 19, TEAL, True, "end")
    text(
        40,
        91,
        f"第 169 轮 B 路下单　·　每窗 {study.N} 笔，按客户端计时，未计入加购和预热",
        18,
        MUTED,
    )

    rect(32, 112, 1176, 168, "#eff5f7")
    text(52, 148, "比较窗口", 18, INK, True)
    text(224, 148, "下单耗时中位数", 18, INK, True)
    for x, condition in ((879, "≥180"), (1094, ">250")):
        text(x, 148, condition + " 毫秒的订单", 18, INK, True, "middle")
    for i, (sample, stage, kind) in enumerate(
        ((old, example["baseline"], "基线"), (new, example["window"], "干预"))
    ):
        y = 191 + i * 52
        text(52, y + 7, f"第 {stage} 窗　{kind}", 19)
        bar(224, y, 403, times[i], max(times), MUTED if not i else TEAL)
        text(749, y + 7, f"{times[i]:.1f} 毫秒", 19, INK, True, "end")
        for x, field in ((879, "180"), (1094, "250")):
            text(
                x,
                y + 8,
                f"{sample[field]}/{study.N}",
                23,
                TEAL if field == "250" else INK,
                True,
                "middle",
            )
    for x in (774, 983):
        rect(x, 125, 1, 141, GRID)

    text(
        40,
        329,
        f"{len(data)} 批共 {orders} 笔订单，哪些规则能识别受干预的路径？",
        24,
        INK,
        True,
    )
    text(
        1200,
        328,
        f"各规则在 {controls} 个对照中最多误报 {most} 个"
        if most
        else f"{controls} 个对照中各规则均无误报",
        18,
        TEAL if not most else RUST,
        True,
        "end",
    )
    text(
        40,
        365,
        f"每窗分 A、B 两路，表中为命中数 / 受干预路径观测数。共 {exposed} 个受干预观测，单看 180 毫秒漏掉其中基线已全超标的 {ceiling} 个。",
        17,
        MUTED,
    )
    text(51, 410, "触发条件", 18, INK, True)
    for x, (_, label, color) in zip((357, 798), COLUMNS, strict=True):
        text(x, 410, label, 18, color, True)
    rect(32, 424, 1176, 1, GRID)
    for i, (method, label) in enumerate(METHODS.items()):
        y = 451 + i * 47
        if i % 2:
            rect(32, y - 22, 1176, 44, "#f5f8fa")
        text(51, y + 6, label, 18, INK, i >= 2)
        for x, (mode, _, color) in zip((357, 798), COLUMNS, strict=True):
            hit = metrics[mode, method]["hits"]
            bar(x, y, 293, hit, exposed, color)
            text(x + 388, y + 7, f"{hit}/{exposed}", 21, color, True, "end")

    rect(32, 631, 1176, 55, "#fff2e8")
    text(
        51,
        666,
        f"两路同时受干预的 {both + one + missed} 个窗口中，扣除另一路变化后，双档规则两路都报 {both} 窗，只报一路 {one} 窗，两路都漏 {missed} 窗。",
        18,
        RUST,
        True,
    )
    text(
        40,
        726,
        "占比升高至少 4 个百分点或中位数增加至少 25 毫秒，分别触发对应规则。两路都变慢时，做差会抵消共同变化。",
        17,
        MUTED,
    )
    text(
        40,
        762,
        "基线取同批同路最近未加入口延迟的前窗。统计单位为路径和窗口的组合，未评估 Agent 准确率。",
        17,
        MUTED,
    )
    et.indent(svg)
    return et.tostring(svg, encoding="unicode") + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    chart = render(study.analyze())
    if args.check:
        study.require(FILE.read_text(encoding="utf8") == chart)
    else:
        with FILE.open("x", encoding="utf8", newline="\n") as output:
            output.write(chart)


if __name__ == "__main__":
    main()
