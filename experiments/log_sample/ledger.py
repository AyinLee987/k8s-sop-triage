"""Same-evidence self-review. The intervention flags numerical fields, never the diagnoses."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from statistics import median

from experiments.log_sample import revision, revision_score
from triage import holmes_io

_REQUIRE = revision._require
ASSISTED = (2, 4, 6)
_FIELDS = ("慢请求数", "下单数", "慢下单数", "失败下单数", "慢非错误数", "下单中位数", "全体P90")
RULES = """七次独立排障。每题给出一个前端日志回包的全部完成行。每项为 原页行号/类别/HTTP状态/耗时毫秒，O 是下单，P 是其他。其他行已经移除。不能跨题。慢指耗时至少180毫秒。下单只认2xx成功，其他类别状态小于400计非错误。
每题按序给十项，不能用程序计算。
1 慢请求数
2 下单数
3 慢下单数
4 失败下单数
5 慢且属于非错误的请求数，含两种类别
6 下单耗时中位数，偶数取正中两笔的平均值，不取整，无下单填null
7 全体完成行P90，按耗时从小到大排序后取从0开始下标 floor(0.9×行数) 的耗时，无完成行填null
8 所有慢请求都是下单
9 所有下单都慢
10 所有慢请求都属于错误
第8到10项只针对本页。若存在反例，给出原页行号最小的反例，用整数表示。若前提类别为空，填"U"。若前提类别非空且判断成立，填"T"。
只返回一个 JSON 对象，题号 A 至 G 各对应一个十项数组。
"""
CHECK = """保持证据不变，独立复核上次回答，必要时改正。所有数字与结论都可重查。仍按原题十项顺序，以完整的 JSON 对象重新回答。
"""
EXTRA = """本地检查仅比较前七个数值字段与同页完成记录。下列字段不吻合，请在原页复查。未核对第8到10项。
"""


def _project(rows):
    result = []
    ids = set()
    for line, row in enumerate(rows, 1):
        if row[revision.EVENT] != "request complete":
            continue
        _REQUIRE(row[revision.ID] and row[revision.ID] not in ids)
        ids.add(row[revision.ID])
        order = row[revision.METHOD] == "POST" and row[revision.PATH] == "/cart/checkout"
        result.append((line, "O" if order else "P", row[revision.STATUS], row[revision.MS]))
    return result


def groups():
    pages, _ = revision.sample()
    _REQUIRE(revision.digest(pages) == revision_score._SHEETS)
    ordered = sorted(map(_project, pages), key=len, reverse=True)
    result = [{} for _ in range(3)]
    for i, rows in enumerate(ordered):
        # Balance long and short pages without using answers or reader choices.
        j = i % 3 if (i // 3) % 2 == 0 else 2 - i % 3
        result[j][chr(65 + i // 3)] = rows
    return result


def totals(rows):
    times = sorted(ms for _, _, _, ms in rows)
    orders = [ms for _, kind, _, ms in rows if kind == "O"]
    failed = sum(kind == "O" and not 200 <= status < 300 for _, kind, status, _ in rows)
    healthy = sum(
        ms >= 180 and (200 <= status < 300 if kind == "O" else status < 400) for _, kind, status, ms in rows
    )
    return [
        sum(t >= 180 for t in times),
        len(orders),
        sum(t >= 180 for t in orders),
        failed,
        healthy,
        median(orders) if orders else None,
        times[int(0.9 * len(times))] if times else None,
    ]


def matches(value, expected, position):
    if expected is None:
        return value is None
    if position == 5:
        return type(value) in (float, int) and value == expected
    return type(value) is int and value == expected


def _mismatches(group, previous):
    _REQUIRE(type(previous) is dict and previous.keys() == group.keys())
    for label, rows in group.items():
        answer = previous[label]
        _REQUIRE(type(answer) is list and len(answer) == 10)
        totals_for_page = totals(rows)
        fields = [name for j, name in enumerate(_FIELDS) if not matches(answer[j], totals_for_page[j], j)]
        if fields:
            yield label + " " + "、".join(fields)


def sheet(group):
    lines = [RULES]
    for label, rows in group.items():
        entries = [f"{i}/{kind}/{status}/{ms}" for i, kind, status, ms in rows]
        lines.append(label)
        lines.extend(" ".join(entries[i : i + 8]) for i in range(0, len(entries), 8))
        if not entries:
            lines.append("无完成行")
    return "\n".join(lines) + "\n"


def review(group, previous, assisted):
    mismatches = list(_mismatches(group, previous))
    if not assisted:
        return CHECK
    return CHECK + EXTRA + ("\n".join(mismatches) if mismatches else "无") + "\n"


def digest(books):
    # Freeze the entire display, assignments and possible hint labels.
    h = hashlib.sha256()
    h.update(revision._encode([CHECK, EXTRA, _FIELDS, ASSISTED]).encode())
    for group in books:
        h.update(sheet(group).encode())
        h.update(revision._encode([totals(rows) for rows in group.values()]).encode())
    return h.hexdigest()


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--out", type=Path)
    cli.add_argument("--second", type=int, choices=range(1, 7))
    args = cli.parse_args(argv)
    books = groups()
    signature = digest(books)
    if args.second is not None:
        n = args.second
        _REQUIRE(
            args.out is not None and (args.out / "digest.txt").read_text(encoding="utf8") == signature + "\n"
        )
        answer = holmes_io.parse_object((args.out / f"first-{n}.json").read_text(encoding="utf8"))
        revision.write(args.out / f"second-{n}.txt", review(books[(n - 1) % 3], answer, n in ASSISTED))
    elif args.out is not None:
        args.out.mkdir(parents=True, exist_ok=False)
        revision.write(args.out / "digest.txt", signature + "\n")
        for n in range(1, 7):
            revision.write(args.out / f"first-{n}.txt", sheet(books[(n - 1) % 3]))
    print(json.dumps({"digest": signature, "completed": [sum(map(len, g.values())) for g in books]}))


if __name__ == "__main__":
    main()
