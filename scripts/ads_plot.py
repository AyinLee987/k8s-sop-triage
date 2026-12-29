"""Render the two ad switchbacks with comparable P95s and within-pair changes."""

import argparse
from xml.etree import ElementTree as et

from scripts import ads_replay as study

FILE = study.FILE.with_suffix(".svg")
INK = "#142c3e"
MUTED = "#466175"
GRID = "#d4e1e7"
SIDES = {"target": "#ae4718", "control": "#006e67"}
PAGES = {"home": "首页", "product": "商品页"}
PERIODS = {"healthy": "健康期", "early": "早期", "late": "晚期"}


def render(data):
    result = study.replay(data)
    study.require(result["valid"])
    rounds, gates = result["rounds"], result["gates"]
    samples = [r[phase][route] for r in rounds for phase in PERIODS for route in PAGES]
    count = 2 * sum(s["pairs"] for s in samples)
    success = 2 * sum(s["complete"] for s in samples)
    ceiling = max(1, max(s[key]["frontend_p95_ms"] for s in samples for key in SIDES))

    title = "广告服务缩至零副本，页面内容和耗时怎么变？"
    svg = et.Element(
        "svg",
        xmlns="http://www.w3.org/2000/svg",
        width="1240",
        height="802",
        viewBox="0 0 1240 802",
        role="img",
        attrib={
            "aria-labelledby": "title description",
            "font-family": "Segoe UI, Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif",
        },
    )
    et.SubElement(svg, "title", id="title").text = title
    et.SubElement(svg, "desc", id="description").text = (
        "两轮依次缩容 A、B 侧，每轮分首页和商品页。每行上方为实验侧，下方为同步对照。"
        "广告按 HTML 同时有链接和文字计。前端 P95 共用比例尺，右列单独计算配对差中位数的变化。"
    )

    def text(x, y, value, size=17, color=INK, bold=False, anchor="middle"):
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
        ).text = str(value)

    def rect(x, y, w, h, fill):
        et.SubElement(
            svg, "rect", x=str(x), y=str(y), width=str(w), height=str(h), fill=fill
        )

    rect(0, 0, 1240, 802, "white")
    text(38, 50, title, 30, INK, True, "start")
    text(
        1200,
        48,
        f"{success:,}/{count:,} 次 HTTP 200 且主内容标记齐全",
        20,
        SIDES["control"],
        True,
        "end",
    )
    sizes = "、".join(str(study.SIZES[k] // 2) for k in PERIODS)
    text(
        40,
        91,
        f"轻载对照　·　每轮每页在健康期、早期、晚期分别测 {sizes} 对",
        17,
        MUTED,
        False,
        "start",
    )
    for x, key, label in (
        (774, "target", "上行　实验侧（当轮缩容）"),
        (1030, "control", "下行　同步对照侧"),
    ):
        rect(x, 78, 25, 11, SIDES[key])
        text(x + 35, 91, label, 17, SIDES[key], True, "start")

    rect(28, 117, 1184, 82, "#eaf1f4")
    text(115, 166, "实验侧与页面", 18, INK, True)
    text(323, 149, "含广告的响应", 19, INK, True)
    text(323, 181, "健康期   →   晚期", 16, MUTED)
    text(737, 149, "两侧各自的前端 P95（毫秒）", 19, INK, True)
    columns = (465, 655, 845)
    for x, period in zip(columns, PERIODS.values(), strict=True):
        text(x + 80, 181, period, 16, MUTED)
    text(1119, 149, "配对差中位数变化", 19, INK, True)
    text(1119, 181, "晚期减健康期，毫秒", 16, MUTED)
    rect(28, 391, 1184, 192, "#f5f8fa")

    for j, r in enumerate(rounds):
        top = 199 + 192 * j
        text(78, top + 86, r["target"], 26, INK, True)
        text(78, top + 115, f"第 {j + 1} 轮", 16, MUTED)
        rect(122, top + 96, 1090, 1, GRID)
        for k, (route, label) in enumerate(PAGES.items()):
            mid = top + 48 + 96 * k
            text(158, mid + 7, label, 19, INK, True)
            for i, (side, color) in enumerate(SIDES.items()):
                y = mid - 16 + 32 * i
                before, after = (r[p][route] for p in ("healthy", "late"))
                text(
                    263,
                    y + 6,
                    f"{before[side]['ads']}/{before['pairs']}",
                    18,
                    color,
                    True,
                )
                text(323, y + 6, "→", 17, MUTED)
                text(
                    383,
                    y + 6,
                    f"{after[side]['ads']}/{after['pairs']}",
                    18,
                    color,
                    True,
                )
                for x, phase in zip(columns, PERIODS, strict=True):
                    value = r[phase][route][side]["frontend_p95_ms"]
                    rect(x, y - 6, 106, 12, "#e6edf1")
                    rect(x, y - 6, round(106 * value / ceiling, 3), 12, color)
                    text(x + 161, y + 6, value, 17, color, True, "end")
            delta = r["effects"]["late"][route]["frontend_shift_ms"]
            text(1119, mid + 8, f"{delta:+g}" if delta else "0", 24, INK, True)
        rect(28, top + 192, 1184, 1, GRID)
    for x in (211, 436, 1027):
        rect(x, 117, 1, 466, GRID)

    def verdict(key):
        pages = "、".join(label for route, label in PAGES.items() if gates[route][key])
        return pages + "两轮均达到" if pages else "没有页面在两轮都达到"

    rect(28, 603, 1184, 83, "#ebf5f4")
    for x, condition, answer in (
        (
            227,
            "商品页广告出现率比对照低至少 90 个百分点",
            "两轮均达到" if gates["product"]["ad_loss_ge90pp"] else "未在两轮同时达到",
        ),
        (620, "配对差中位数增加至少 25 毫秒", verdict("median_ge25")),
        (
            1012,
            "慢请求占比差增加至少 4 个百分点",
            verdict("slow_ge4pp"),
        ),
    ):
        text(x, 634, condition, 16, MUTED)
        text(x, 669, answer, 19, INK, True)
    for x in (427, 813):
        rect(x, 614, 1, 61, GRID)

    text(
        38,
        720,
        "早期、晚期分别在服务端点清空至少 2、10 分钟后开始。广告计数要求 HTML 同时包含链接与文字。",
        16,
        MUTED,
        False,
        "start",
    )
    text(
        38,
        750,
        "每对前端耗时先算实验侧减对照侧，再取中位数。慢请求为至少 180 毫秒，占比差也按晚期减健康期计算。",
        16,
        MUTED,
        False,
        "start",
    )
    text(
        38,
        780,
        "两侧共用部分服务。即使配对差变化接近零，两侧仍可能一起变慢，不能据此排除共同影响。",
        16,
        INK,
        True,
        "start",
    )
    et.indent(svg)
    return et.tostring(svg, encoding="unicode") + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    content = render(study.h.get(study.FILE))
    if args.check:
        study.require(FILE.read_text(encoding="utf8") == content)
    else:
        with FILE.open("x", encoding="utf8", newline="\n") as out:
            out.write(content)


if __name__ == "__main__":
    main()
