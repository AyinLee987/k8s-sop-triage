"""R287. Plot success-only probe counts and paired V4 dispositions for the same tickets."""

from __future__ import annotations

from xml.sax.saxutils import escape

from scripts import ticket_probe_archive as archive

SVG = archive.DOC.with_suffix(".svg")
SERVICES = {
    "frontend": "前端",
    "productcatalogservice": "商品目录",
    "cartservice": "购物车",
    "redis-cart": "Redis",
    "currencyservice": "汇率",
}
TICKETS = {
    "FL04": "目录网络 + 前端限流",
    "FL09": "目录应用等待",
    "FL02": "购物车网络",
    "FL03": "Redis 网络",
    "FL01": "汇率服务限流",
}
NAMES = {"original": "原稿", "A": "重读", "B": "加成败", "C": "再加耗时"}
STATES = {
    "yes": ("通过", "#006154", "#d6f3eb"),
    "no": ("未过", "#8c3834", "#fae6e4"),
    "split": ("分歧", "#76520e", "#fff1ce"),
    "missing": ("缺判", "#475166", "#e9edf3"),
}
INK, NOTE, FAINT = "#172b40", "#465f76", "#e6edf3"


def measured(rows):
    valid = [r for r in rows if r["status"] == "ok"]
    archive.need(
        len(valid) == 11
        and len(rows) == 16
        and all(r["status"] in ("no_probe", "ok") for r in rows)
    )
    archive.need(
        all(
            r["failed"] == r["unknown"] == 0
            and (r["service"] in SERVICES or not r["slow"])
            for r in valid
        )
    )
    out = []
    for service in SERVICES:
        (row,) = [r for r in valid if r["service"] == service]
        archive.need(0 <= row["slow"] <= row["success"] and row["success"] >= 4)
        out.append((row["slow"], row["success"]))
    return out, sum(r["success"] for r in valid)


def render(data):
    results = data["summary"]["cases"]
    archive.need(set(results) == set(TICKETS) == set(data["cases"]))
    svg = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1192 578" width="1192" height="578" role="img" aria-labelledby="title desc">',
        '<title id="title">五道 V4 现场题的容器存活检查和诊断盲评</title>',
        '<desc id="desc">左侧为超过一百毫秒的成功检查次数与总成功次数，右侧为各组整题通过情况。相同题号共用一份原稿。</desc>',
        '<rect width="1192" height="578" fill="white"/>',
        '<g font-family="Segoe UI,Microsoft YaHei,Noto Sans CJK SC,sans-serif">',
    ]

    def text(x, y, label, size=16, color=INK, bold=False, anchor="start"):
        svg.append(
            f'<text x="{x}" y="{y}" font-size="{size}" fill="{color}" font-weight="{650 if bold else 400}" text-anchor="{anchor}">{escape(str(label))}</text>'
        )

    def rect(x, y, w, height, color, r=0):
        svg.append(
            f'<rect x="{x}" y="{y}" width="{w}" height="{height}" rx="{r}" fill="{color}"/>'
        )

    cells = [measured(data["cases"][k]["probe"]["rows"]) for k in TICKETS]
    total = sum(n for _, n in cells)
    slow = sum(a for counts, _ in cells for a, _ in counts)
    rect(32, 26, 6, 27, "#00796b", 2)
    text(53, 49, "探针都成功时，耗时能否帮 Agent 改对诊断？", 26, bold=True)
    text(1158, 48, "V4   /   R287", 16, NOTE, True, "end")
    text(
        33,
        84,
        f"五次现场调查，共 {total:,} 次成功检查，{slow} 次超过 100 ms。每题在同一份现场原稿上增加不同信息。",
        17,
        NOTE,
    )
    rect(32, 108, 247, 3, INK)
    rect(296, 108, 489, 3, "#b45b12")
    rect(803, 108, 356, 3, "#00796b")
    text(32, 139, "现场故障", 17, bold=True)
    text(296, 139, "超过 100 ms 次数 / 成功次数", 17, bold=True)
    text(803, 139, "整题盲评", 17, bold=True)
    text(32, 172, "题号", 15, NOTE)
    text(103, 172, "实际注入条件", 15, NOTE)
    for i, name in enumerate(SERVICES.values()):
        text(340 + 100 * i, 172, name, 16, NOTE, True, "middle")
    for i, name in enumerate(NAMES.values()):
        text(844 + i * 91, 172, name, 16, NOTE, True, "middle")
    for i, ((k, label), (counts, _)) in enumerate(
        zip(TICKETS.items(), cells, strict=True)
    ):
        y = 186 + i * 57
        rect(32, y, 1127, 1, FAINT)
        text(32, y + 35, k, 16, NOTE, True)
        text(103, y + 35, label, 16, INK, True)
        for j, (n, d) in enumerate(counts):
            x = 340 + 100 * j
            if n:
                rect(x - 44, y + 8, 88, 41, "#fff0d9", 6)
            text(x, y + 35, f"{n}/{d}", 18, "#974300" if n else NOTE, bool(n), "middle")
        for j, a in enumerate(NAMES):
            label, fg, bg = STATES[results[k][a]["v4"]]
            x = 844 + 91 * j
            rect(x - 38, y + 10, 76, 37, bg, 6)
            text(x, y + 34, label, 16, fg, True, "middle")
    rect(32, 471, 1127, 1, FAINT)
    text(32, 505, "探针", 15, INK, True)
    text(
        96,
        505,
        "每题 11 个容器有读数，表外另外 6 个均未超过该阈值。检查频率及协议不同，耗时不能单独证明网络故障。",
        15,
        NOTE,
    )
    text(32, 533, "判卷", 15, INK, True)
    text(
        96,
        533,
        "原稿需双判都过。重读、加成败、再加耗时各独立复核两遍，每稿双判，四次均过才算通过。分歧和缺判均未计入通过。",
        15,
        NOTE,
    )
    text(
        96,
        558,
        "沿用 V4 对机制暂时未定的判分。五题都已见过，重复判卷不会增加独立故障数。",
        15,
        NOTE,
    )
    return "\n".join([*svg, "</g>", "</svg>", ""])


if __name__ == "__main__":
    archive.need(SVG.read_text(encoding="utf8") == render(archive.check()))
    print("OK")
