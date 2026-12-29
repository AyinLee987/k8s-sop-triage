"""Generate a reviewable map of all 44 initial resource selections."""

from __future__ import annotations

import argparse
import sys
from xml.sax.saxutils import escape

from scripts import checkout_receiver_plot as base
from scripts import checkout_resource_votes as vote

task = vote.task
score = vote.score
FILE = vote.FILE.with_suffix(".svg")
INK = "#162e43"
MUTED = "#415f77"
TEAL = "#00634f"
GOLD = "#844414"
NAMES = {
    **task.SHARED,
    "A": "A 目录",
    "B": "B 目录",
    "L": "A 结算",
    "M": "B 结算",
    "ordersA": "A 订单",
    "ordersB": "B 订单",
}
OTHER = {
    "joint": "联合查询",
    "no_call": "未查",
    "unverified": "不可核",
    "invalid": "无效",
}
COLUMNS = [(d, a) for d in task.ORDERS for a in task.ARMS]


def name(row):
    kind = row["kind"]
    if kind in OTHER:
        return OTHER[kind]
    return " → ".join(NAMES.get(v, "无效") for v in row["requested"])


def render(data, observations):
    result = vote.analyze(data, observations)
    entries = task.tasks(observations)
    records = score.replay(entries, data["records"])
    cells = {(r["stage"], r["order"], r["arm"]): r for r in records.values()}
    require = vote.require
    require(len(cells) == 44)
    gains = result["checkout_gains"]
    title = f"补上 25 毫秒档后，4 次结算延迟中有 {len(gains)} 次在两种排列下都改为先查对应结算"
    if all(r["kind"] == "order" and len(r["requested"]) == 2 for r in records.values()):
        changed = result["paired"]["within_two"]["C_only"]
        title = f"44 次都先查订单。加 25 毫秒档后，两种排列下都新增查到目标的只有 {len(changed)} 窗"
    lines = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="872" viewBox="0 0 1200 872" role="img" aria-labelledby="title desc" font-family="Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif">',
        f'<title id="title">{title}</title>',
        '<desc id="desc">每行一个模拟窗口。每个单元格为 Sol 实际查询对象，四列按两种展示顺序和两种探针资料排列。带勾表示两次内取得受干预服务的 CPU 页。</desc>',
    ]
    add = lines.append

    def box(x, y, w, z, fill):
        add(f'<rect x="{x}" y="{y}" width="{w}" height="{z}" fill="{fill}"/>')

    def label(x, y, s, size=16, ink=INK, anchor="middle", heavy=False):
        add(
            f'<text x="{x}" y="{y}" font-size="{size}" fill="{ink}" text-anchor="{anchor}" font-weight="{700 if heavy else 400}">{escape(str(s))}</text>'
        )

    box(0, 0, 1200, 872, "white")
    label(37, 46, title, 28, INK, "start", True)
    label(
        38,
        80,
        "每格按实际查询顺序排列，打勾表示两次内查到目标。互换甲乙称呼时也反转了菜单，表中已还原到 A、B 两路。",
        17,
        MUTED,
        "start",
    )
    xs = [425, 633, 855, 1063]
    box(25, 101, 1150, 79, "#eff4f8")
    for x, group in [(529, "甲为 A 路"), (959, "甲为 B 路 · 菜单反转")]:
        label(x, 129, group, 18, INK, heavy=True)
    label(68, 163, "窗口", 16, MUTED)
    label(192, 163, "加延迟的位置", 16, MUTED)
    for x, (_, arm) in zip(xs, COLUMNS, strict=True):
        label(x, 162, "已有 100 ms 档" if arm == "B" else "再加 25 ms 档", 16, MUTED)
    for stage, code in enumerate(score.ORDER, 1):
        y = 184 + 35 * (stage - 1)
        add(f'<g id="window-{stage}">')
        if stage % 2:
            box(25, y, 1150, 34, "#f6f8fa")
        label(68, y + 23, f"{stage:02}", 15, MUTED)
        label(192, y + 23, base.TARGET[code], 17, INK, heavy=code in "LM")
        if stage in result["paired"]["within_two"]["C_only"]:
            label(296, y + 22, "新增", 14, TEAL, heavy=True)
        for x, (d, a) in zip(xs, COLUMNS, strict=True):
            r = cells[stage, d, a]
            hit = r["within_two"]
            if hit:
                box(x - 97, y, 194, 34, "#d8f1e8")
                add(
                    f'<path d="M{x - 88} {y + 16}l5 5 10 -11" fill="none" stroke="{TEAL}" stroke-width="2.5"/>'
                )
            color = TEAL if hit else GOLD if r["issue"] else INK
            label(x, y + 23, name(r), 16, color, heavy=hit)
        add("</g>")
    box(25, 580, 1150, 148, "#ecf2f6")
    fields = [
        ("selected", "单独首查命中"),
        ("received", "首次有效回包命中"),
        ("within_two", "两次内取得目标"),
        ("plan", "交班首选命中"),
    ]
    for i, (key, title) in enumerate(fields):
        y = 609 + 33 * i
        add(f'<g id="totals-{key}">')
        label(43, y, title, 17, INK, "start", i == 0)
        for x, (order, arm) in zip(xs, COLUMNS, strict=True):
            col = order + arm
            if key == "plan":
                n = result["plans"]["by_cell"][col].get("hits", 0)
            else:
                n = sum(result["calls"][col][p][key] for p in score.POSITIONS[:-1])
            label(x, y, f"{n}/8", 19, TEAL if i == 0 else INK, heavy=i == 0)
        add("</g>")
    box(743, 108, 1, 614, "#c8d6de")
    foot = [
        "服务名表示查看该服务的 CPU 计数，订单表示查看逐笔时间。选订单也可能有用。未查、同批多查均不算单独命中。",
        "每列只对 8 个干预窗计分。另有 3 窗不加入口延迟，B 路仍有应用内等待。共享购物车在每窗只计一个服务。",
        "新增要求两种排列下都从未取得变为取得，且四次均可比较。交班首选指下一步计划，可以不同于已查对象。",
        "本地 Kubernetes 采集后归档。44 次 Sol high 仅访问同窗归档。命中只说明选中了该服务，不能证明已诊断原因。",
    ]
    for i, t in enumerate(foot):
        label(38, 760 + 29 * i, t, 16, MUTED, "start")
    return "\n".join([*lines, "</svg>", ""])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--check", action="store_true")
    args = p.parse_args()
    read = task.study.replica.timing.read
    content = render(read(vote.FILE), read(task.study.FILE))
    if args.check:
        if FILE.read_text(encoding="utf-8") != content:
            raise SystemExit("resource chart out of date")
    else:
        sys.stdout.buffer.write(content.encode("utf-8"))


if __name__ == "__main__":
    main()
