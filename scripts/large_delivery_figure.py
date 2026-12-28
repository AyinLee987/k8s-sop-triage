"""Generate a self-contained, aggregate-only figure from the marked delivery table."""

from __future__ import annotations

import csv
import sys
from collections import Counter
from pathlib import Path
from xml.sax.saxutils import escape

NAMES = {
    "frontend": "商店前端",
    "loadgenerator": "压测程序",
    "recommendationservice": "推荐服务",
}


def counts(rows):
    groups = Counter()
    expected = {
        (name, arm, str(i))
        for name in NAMES
        for arm in ("full", "selected")
        for i in range(1, 4)
    }
    for row in rows:
        name, arm = row["stream"], row["arm"]
        expected.remove((name, arm, row["set"]))
        if (
            row["issues"]
            or row["status"] != "0"
            or row["actions"] != row["receipts"]
            or row["actions"] != "1"
            or int(row["sent_bytes"]) <= 0
            or int(row["received_bytes"]) <= 0
        ):
            raise ValueError("not a verified single-read session")
        for key in ("mcp_marks", "exact"):
            marks = row[key]
            if len(marks) != 3 or set(marks) - set("01"):
                raise ValueError("unknown visibility")
            for col, flag in enumerate(marks):
                groups[name, arm, key, col] += int(flag)
    if expected:
        raise ValueError("missing session")
    return groups


def figure(rows):
    groups = counts(rows)
    missed = 54 - sum(n for (_, _, k, _), n in groups.items() if k == "mcp_marks")
    correct = sum(n for (_, _, k, _), n in groups.items() if k == "exact")
    title = f"公开记录缺少 {missed} 个标记，Sol 交接正确 {correct} / 54 个"
    svg = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="1120" height="618" viewBox="0 0 1120 618" font-family="Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif" role="img" aria-labelledby="title desc">',
        f'<title id="title">{escape(title)}</title>',
        '<desc id="desc">每个服务用两个读法各测三次，分别核实首、中、尾的随机标记。</desc>',
    ]

    def rect(x, y, w, height, fill, r=0):
        svg.append(
            f'<rect x="{x}" y="{y}" width="{w}" height="{height}" fill="{fill}" rx="{r}"/>'
        )

    def label(x, y, body, size=17, weight=400, color="#18334a", anchor="start"):
        svg.append(
            f'<text x="{x}" y="{y}" text-anchor="{anchor}" font-size="{size}" font-weight="{weight}" fill="{color}">{escape(str(body))}</text>'
        )

    rect(0, 0, 1120, 618, "#ffffff")
    label(40, 40, "排障轨迹复核     /     18 次独立读取", 16, 700, "#11675c")
    label(40, 86, title, 33, 700)
    label(
        40,
        122,
        "在日志首部、中部和尾部各加一个随机标记。每个位置测 3 次，核对记录与最终答卷。",
        19,
        400,
        "#405365",
    )
    for x, name in ((395, "MCP 完成事件中可查"), (756, "最终行号及标记都正确")):
        label(x + 150, 175, name, 19, 700, anchor="middle")
        for i, v in enumerate(("首部", "中部", "尾部")):
            label(x + 50 + i * 100, 206, v, 16, 400, "#52687c", "middle")
    label(40, 206, "读取方式", 16, 400, "#52687c")
    label(184, 206, "日志来源", 16, 400, "#52687c")
    label(346, 206, "返回行数", 16, 400, "#52687c", "end")
    for i, arm in enumerate(("full", "selected")):
        y = 220 + 154 * i
        rect(32, y, 1056, 140, "#f3f6f9", 8)
        label(51, y + 76, "读取整页" if not i else "只取目标行", 18, 700)
        for j, (name, display) in enumerate(NAMES.items()):
            yy = y + 9 + 42 * j
            label(184, yy + 25, display)
            lines = {
                int(r["lines"]) for r in rows if r["stream"] == name and r["arm"] == arm
            }
            if len(lines) != 1:
                raise ValueError("unequal row counts")
            label(346, yy + 25, f"{lines.pop():,}", 17, 400, "#405365", "end")
            for x, key in ((395, "mcp_marks"), (756, "exact")):
                for col in range(3):
                    n = groups[name, arm, key, col]
                    rect(
                        x + 100 * col + 7,
                        yy,
                        86,
                        36,
                        "#d7eee8" if n == 3 else "#ffe2c2",
                        6,
                    )
                    label(
                        x + 100 * col + 50,
                        yy + 25,
                        f"{n} / 3",
                        18,
                        700,
                        "#11584f" if n == 3 else "#8c3709",
                        "middle",
                    )
    rect(40, 546, 5, 47, "#117b6e", 2)
    label(58, 562, "先核对工具实际返回，再判断当时能否查到证据。", 19, 700)
    label(
        58,
        591,
        "每次只允许一次查询。判对能证明对应行可取，无法证明整页都被读过。",
        16,
        400,
        "#52687c",
    )
    return "\n".join([*svg, "</svg>"])


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf8")
    with (Path(__file__).resolve().parents[1] / "docs" / "LARGE_DELIVERY.csv").open(
        encoding="utf8"
    ) as stream:
        print(figure(list(csv.DictReader(stream))))
