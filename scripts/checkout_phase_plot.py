"""R172. Visualize the difference between a same-lane change and a parallel gap."""

import argparse
import sys
from collections import Counter
from xml.sax.saxutils import escape

from scripts import checkout_phase_tasks as task

FILE = task.phase.FILE.with_name("CHECKOUT_PHASES.svg")
LABEL = {"open": "待定", "pre": "支付前", "post": "支付后"}
INK = "#102f43"
MUTED = "#465e6b"
TEAL = "#006853"
ORANGE = "#9a410f"
ORDER = ("pre", "post", "open")
SAMPLES = [("R169", 2, "A"), ("R172", 4, "B")]


def matrix(cases):
    return Counter(
        (task.direction(x), task.direction(x, "peer")) for x in cases.values()
    )


def render(cases):
    info = task.precheck(cases)
    task.require(info["ready"])
    counts = matrix(cases)
    n = len(cases)
    flips = counts["pre", "post"] + counts["post", "pre"]
    changes = sum(v for (a, b), v in counts.items() if a != b)
    title = f"{n} 道题中，换用另一路作对照，{changes} 道判定改变，含 {flips} 道方向相反"
    rows = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="1140" height="780" viewBox="0 0 1140 780" role="img" aria-labelledby="title desc" font-family="Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif">',
        f'<title id="title">{title}</title>',
        '<desc id="desc">上表按同路前窗和同窗另一路交叉列出任务数。下方展示两道题。相同路本次的支付前后耗时，分别减去两组不同参照。</desc>',
    ]
    add = rows.append

    def box(x, y, w, h, ink):
        add(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{ink}"/>')

    def label(x, y, text, size=17, color=INK, anchor="start", bold=False):
        add(
            f'<text x="{x}" y="{y}" fill="{color}" font-size="{size}" text-anchor="{anchor}" font-weight="{700 if bold else 400}">{escape(str(text))}</text>'
        )

    box(0, 0, 1140, 780, "#ffffff")
    label(38, 52, title, 29, bold=True)
    label(
        39,
        90,
        "工单问这一路比以前慢在哪一段。另一条路即使同时采样，也可能一直有不同的等待时间。",
        19,
        MUTED,
    )
    label(41, 147, "单位为题数", 16, MUTED)
    label(226, 147, "各列表示和同窗另一路比较的结果", 17, bold=True)
    for j, k in enumerate(ORDER):
        x = 221 + 113 * j
        label(x + 55, 180, LABEL[k], 17, MUTED, "middle")
        y = 192 + j * 47
        label(40, y + 29, "与自身历史比", 15, MUTED)
        label(205, y + 29, LABEL[k], 17, INK, "end", True)
        for t, d in enumerate(ORDER):
            same = d == k
            flip = {k, d} == {"pre", "post"}
            cell = 221 + 113 * t
            box(
                cell,
                y,
                110,
                44,
                "#e2f3ee" if same else "#ffe1c8" if flip else "#eef2f5",
            )
            label(
                cell + 55,
                y + 30,
                counts[k, d],
                21,
                TEAL if same else ORANGE if flip else INK,
                "middle",
                True,
            )

    label(610, 147, "如果直接把两路差距当成同路变化", 19, bold=True)
    summaries = [
        (flips, "支付前、支付后的方向颠倒", ORANGE),
        (sum(counts["open", k] for k in ORDER[:2]), "本来证据不足，却给出了方向", INK),
        (sum(counts[k, "open"] for k in ORDER[:2]), "原本能定方向，改判为待定", INK),
        (n - changes, "判定一致，仍需核对参照来源", TEAL),
    ]
    for i, (number, detail, ink) in enumerate(summaries):
        y = 192 + 43 * i
        label(612, y, f"{number} 题", 20, ink, bold=True)
        label(690, y, detail, 18, ink)
    box(38, 362, 1064, 1, "#cbd7dd")
    label(38, 403, "同一批订单，换一个参照就可能得到相反的结论", 23, bold=True)
    label(
        39,
        436,
        "各段中位数之差（本次减参照，毫秒）。线段为可能范围，竖线为零。正数表示本次更慢。",
        17,
        MUTED,
    )

    def scale(x, y, interval, color):
        a, b = interval
        task.require(-85 <= a <= b <= 225)
        zero = x + 60
        box(x, y - 1, 212, 2, "#d5dfe6")
        box(zero, y - 12, 1.5, 24, MUTED)
        box(zero + a * 0.67, y - 4, (b - a) * 0.67, 8, color)
        label(x + 222, y + 5, f"{a:+} 至 {b:+}".replace("-", "−"), 16, color, bold=True)

    box(31, 456, 1078, 38, "#edf3f7")
    for x, k in [
        (42, "本次"),
        (162, "参照"),
        (286, "支付前增量"),
        (625, "支付后增量"),
        (987, "增幅较大¹"),
    ]:
        label(x, 482, k, 17, INK, bold=True)
    for nrow, key in enumerate(SAMPLES):
        run, num, lane = key
        other = "B" if lane == "A" else "A"
        item = cases[key]
        y = 519 + 92 * nrow
        if nrow:
            box(31, y - 24, 1078, 90, "#f6f9fb")
        label(42, y + 5, f"{run} · {lane}", 17, INK, bold=True)
        label(42, y + 42, f"第 {num} 窗", 16, MUTED)
        for j, ref in enumerate(["history", "peer"]):
            r = task.phase.compare(item["now"], item[ref])
            dy = y + 41 * j
            label(162, dy + 5, f"{lane} 路此前" if j == 0 else f"{other} 路当时", 17)
            for x, k in [(286, "pre"), (625, "post")]:
                scale(
                    x,
                    dy,
                    r[k],
                    (TEAL if j == 0 else ORANGE) if k == r["choice"] else MUTED,
                )
            label(
                988,
                dy + 5,
                LABEL[r["choice"] or "open"],
                18,
                TEAL if j == 0 else ORANGE,
                bold=True,
            )
    label(
        38,
        710,
        "¹ 仅当某段增量下界大于零且严格超过另一段的上界，才判为该段。每段计入 20 毫秒误差，并按题面向外取整。",
        15,
        MUTED,
    )
    label(
        38,
        741,
        f"本地 Kubernetes 模拟订单，每路每窗 12 笔。{n} 题来自 {info['windows']} 个窗口，使用同一规则计算，未计入任何模型作答。",
        15,
        MUTED,
    )
    return "\n".join([*rows, "</svg>", ""])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--check", action="store_true")
    args = p.parse_args()
    doc = render(task.examples(task.archives()))
    if args.check:
        if FILE.read_text(encoding="utf-8") != doc:
            raise SystemExit("outdated phase plot")
    else:
        sys.stdout.buffer.write(doc.encode("utf8"))


if __name__ == "__main__":
    main()
