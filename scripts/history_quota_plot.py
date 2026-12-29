"""Plot the R205 proposed actions and manual holds by original secondary index."""

import argparse
from xml.etree import ElementTree as et

from scripts import history_quota_score as score
from scripts.history_form_plot import INK, LINE, MUTED, RUST, TEAL

FILE = score.ROOT / "HOLMES_QUOTA_REVIEW.svg"
TITLES = {
    "FL04-r2.2": "购物车边车限流",
    "FL04-r2.3": "前端限流",
    "FL08-r1.2": "发布期运费请求失败",
    "FL08-r3.2": "购物车限流",
    "FL09-r2.2": "卡种拒付",
    "FL10-r3.2": "配送切换时短暂异常",
    "FV01-r1.2": "目录切换时连接失败",
    "FV01-r2.2": "目录切换时连接失败",
    "FV02-r1.2": "前端限流",
    "FV02-r2.2": "前端限流",
    "FV02-r3.2": "支付网络延迟",
    "FV02-r3.3": "前端限流",
    "FV07-r1.2": "邮件网络延迟",
    "FV07-r2.2": "换汇限流",
    "FV07-r3.2": "换汇限流",
    "FV08-r1.2": "广告缩容",
    "FV08-r2.2": "推荐服务限流",
    "FV08-r2.3": "广告缩容",
}


def cell(group, flagged, held):
    if held:
        return "待核", "white", "#805410"
    if group == 0:
        return ("误移", RUST, "#ffe3d8") if flagged else ("保留", TEAL, "#dcf1ec")
    if group == 1:
        return ("移出", "white", TEAL) if flagged else ("漏报", RUST, "#ffe3d8")
    return ("移出", INK, "#dbe8f6") if flagged else ("保留", MUTED, "#eef2f6")


def chart(data):
    summary = score.summary(data)
    score.require(summary["cost"].get("valid") == 58)
    all_items, positive, past, _ = score.groups()
    score.require(set(TITLES) == set(score.ids(all_items)))
    title = "复核器会把哪些次因移出根因清单？"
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
    ).text = "比较 15 份 HolmesGPT 报告的 18 条次因。前三组按清单提醒提议移项，末组另由程序暂停部分操作。"

    def text(x, y, label, size=16, color=INK, bold=False, anchor="start"):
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
    text(28, 45, title, 27, INK, True)
    text(1092, 44, "HolmesGPT   /   第 205 轮", 17, TEAL, True, "end")
    text(
        28,
        79,
        "每组左、右分别是第一遍和第二遍。前三组只看模型提醒，最后一组在原复核上加程序检查。",
        17,
        MUTED,
    )
    box(28, 99, 1064, 1, LINE)
    for pos, label in [(32, "原稿"), (156, "原表项"), (236, "现象")]:
        text(pos, 130, label, 17, INK, True)
    centers = [485, 655, 825, 995]
    for pos, label in zip(
        centers, ["原复核", "只给索引", "加实测数值", "原复核加拦截"], strict=True
    ):
        text(pos, 130, label, 17, INK, True, "middle")
    y = 146
    for g, (heading, items) in enumerate(
        [
            ("对上题库真因   /   8 项", positive),
            ("已结束的历史影响   /   4 项", past),
            (
                "其他未匹配项   /   6 项，仍可能包含当期业务影响",
                all_items - positive - past,
            ),
        ]
    ):
        box(28, y, 1064, 30, "#eff5f7", 3)
        text(36, y + 21, heading, 16, MUTED, True)
        y += 36
        for slot, i in sorted(items):
            key = f"{slot}.{i}"
            group = "formal" if slot.startswith(score.task.x.FORMAL) else "pilot"
            text(32, y + 20, slot, 16)
            text(183, y + 20, str(i), 16, MUTED, False, "middle")
            text(236, y + 20, TITLES[key], 16)
            for j, a in enumerate(["old", "M", "V", "old"]):
                for r, delta in enumerate([-35, 35]):
                    x = centers[j] + delta
                    z = summary[group][a][r]
                    name, fg, bg = cell(g, key in z["all"], j == 3 and key in z["held"])
                    box(x - 33, y, 66, 27, bg, 4)
                    text(x, y + 19, name, 15, fg, True, "middle")
            y += 34
        y += 6
    score.require(y == 884)
    box(28, 895, 1064, 1, LINE)
    text(
        28,
        925,
        "移出指提议转附记，原始证据仍保留。待核指程序发现业务容器降配，暂停该项撤回，交人工核实。",
        16,
        MUTED,
    )
    text(
        28,
        953,
        "原复核来自第 196 轮。索引与数值组只改变工具摘要里的读数。FV08-r1 没有可补读数，两组共用结果。",
        16,
        MUTED,
    )
    text(
        28,
        981,
        "已见稿件，重复阅读不增加故障样本。只比较有明确引文的清单位置，未按拟议动作重判整题。",
        16,
        MUTED,
    )
    et.indent(svg)
    return et.tostring(svg, encoding="unicode") + "\n"


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--check", action="store_true")
    args = p.parse_args()
    rendered = chart(score.h.get(score.ROOT / "HOLMES_QUOTA_REVIEW.json"))
    if args.check:
        score.require(FILE.read_text(encoding="utf8") == rendered)
    else:
        with FILE.open("x", encoding="utf-8", newline="\n") as fp:
            fp.write(rendered)
