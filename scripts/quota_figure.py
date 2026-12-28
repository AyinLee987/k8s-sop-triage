"""Render the static R115 comparison from the archived cluster observations."""

import json
import sys
from pathlib import Path
from xml.sax.saxutils import escape

from scripts import quota_cross

DOCS = Path(__file__).resolve().parents[1] / "docs"
COLORS = {
    "base": ("双低", "#65778C"),
    "service": ("只升业务", "#007C72"),
    "side": ("只升边车", "#BF581B"),
}


def render(records):
    audit = quota_cross.audit(records)
    cells = {}
    drift = []
    for r in sorted(audit["cells"], key=lambda c: c["phase"]):
        i, arm = r["phase"], r["arm"]
        if (
            set(r["issues"]) - {"parent_window", "drift"}
            or r["counts"]["parent"] is not None
        ):
            raise ValueError("check samples and parent counters")
        n, d = map(sum, zip(*(r["counts"][k] for k in quota_cross.NAMES), strict=True))
        cells[i, arm] = r["median_us"] / 1000, 100 * n / d, "drift" in r["issues"]
        if r["median_us"] > 120000 or 2 * n > d:
            raise ValueError("adjust figure scales")
        if "drift" in r["issues"]:
            start, end = r["halves_us"]
            direction = "上升" if end > start else "下降"
            drift.append(
                (i, arm, f"时段 {i + 1} {direction} {abs(end - start) / 1000:.2f} ms")
            )
    if [(i, a) for i, a, _ in drift] != [(0, "side"), (2, "side")] or audit["continue"]:
        raise ValueError("revisit the instability annotation")
    for i in range(3):
        slow, high, _ = cells[i, "base"]
        fast, service, _ = cells[i, "service"]
        other, side, _ = cells[i, "side"]
        if not (fast < min(slow, other) and side < min(high, service)):
            raise ValueError("revisit headline")

    title = "只升业务时请求更快，只升边车时 Pod 受限周期占比更低"
    svg = [
        (
            '<svg xmlns="http://www.w3.org/2000/svg" width="1080" height="666" viewBox="0 0 1080 666" '
            'font-family="system-ui, Microsoft YaHei, PingFang SC, sans-serif" role="img" aria-labelledby="heading description">'
        ),
        f'<title id="heading">{title}</title>',
        '<desc id="description">三个时段分别比较推荐服务与边车的 CPU 配额。只升边车时两组波动超过阈值，仅比较本次配置。</desc>',
        '<rect width="1080" height="666" fill="#FFFFFF" rx="12"/>',
    ]

    def text(x, y, value, size=17, color="#172F45", weight=400, anchor="start"):
        svg.append(
            f'<text x="{x}" y="{y}" fill="{color}" font-size="{size}" font-weight="{weight}" text-anchor="{anchor}">{escape(value)}</text>'
        )

    def line(x, y, x2, y2, color="#D9E2E9"):
        svg.append(f'<line x1="{x}" y1="{y}" x2="{x2}" y2="{y2}" stroke="{color}"/>')

    text(31, 41, title, 27, weight=700)
    text(1049, 40, "R115  ·  本地集群", 16, "#435E73", 600, "end")
    text(
        32,
        74,
        "3 个 Pod 轮换配置。双低时业务和边车各限 25m，单独调高时升至 250m。仅比较本次配置，不能判定单一慢因。",
        17,
        "#40586B",
    )
    text(32, 113, "时段", 17, weight=600)
    text(108, 113, "CPU 配额", 17, weight=600)
    text(224, 113, "推荐请求耗时", 19, weight=700)
    text(735, 113, "Pod 受限周期占比", 19, weight=700)
    svg.append('<rect x="16" y="287" width="1048" height="132" fill="#F3F7FA"/>')
    for x, step, increment, ticks, unit in [
        (224, 90, 30, 5, " ms"),
        (735, 54, 10, 6, "%"),
    ]:
        for j in range(ticks):
            pos = x + j * step
            line(pos, 154, pos, 551, "#B7C7D3" if not j else "#DDE6ED")
            text(pos, 144, f"{j * increment}{unit}", 14, "#526A7C", 400, "middle")

    for i in range(3):
        line(20, 155 + 132 * i, 1060, 155 + 132 * i)
        text(48, 229 + 132 * i, str(i + 1), 24, weight=700, anchor="middle")
        for j, (arm, (name, color)) in enumerate(COLORS.items()):
            latency, ratio, unstable = cells[i, arm]
            y = 182 + 132 * i + 39 * j
            text(108, y + 6, name, 17, weight=500)
            mark = " *" if unstable else ""
            for x, length, label in [
                (224, latency * 3, f"{latency:.2f} ms{mark}"),
                (735, ratio * 5.4, f"{ratio:.1f}%"),
            ]:
                svg.append(
                    f'<rect x="{x}" y="{y - 8}" width="{length:.2f}" height="16" rx="3" fill="{color}"/>'
                )
                text(round(x + length) + 10, y + 6, label, 17, weight=600)
    line(20, 551, 1060, 551)
    text(
        32,
        582,
        "* 只升边车，后 12 批与前 12 批相比，"
        + "，".join(z for _, _, z in drift)
        + "。两处均超过 20 ms 阈值。",
        16,
        "#923F14",
        600,
    )
    text(
        32,
        614,
        "耗时取第 7 至 30 批，每批 6 笔先取中位数，再取 24 个批中位数的中位数。推荐服务为真实镜像，目录为回环桩。",
        16,
        "#40586B",
    )
    text(
        32,
        644,
        "占比按业务、边车和发压助手的受限周期数之和除以总周期数之和。三个容器的采样窗口不同，未取得父级计数。",
        16,
        "#40586B",
    )
    return "\n".join([*svg, "</svg>", ""])


def figure():
    return render(json.loads((DOCS / "QUOTA_CROSS.json").read_text(encoding="utf8")))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf8")
    print(figure(), end="")
