"""A narrow, three-way citation review. The two report paraphrases use different scopes."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import currency_card
from triage import holmes_io

RULES = (
    "S 为记录支持，R 为记录直接反驳，U 为实际情况无法从这些记录确定。"
    "分别判断每句，实际发生与打印值不同。每句列一到四个相关事件代号。"
    "仅返回按顺序排列的 JSON 数组，每项为判断字母和代号数组组成的二元数组。"
)
HINT = "复核事件类型是否一致，前端首尾属于哪笔请求，以及笼统的首页说法是否指明了请求。"

# Each minimal set is an evidence-coverage check, not a semantic proof.
# Missing fields, omitted pages and the scope of the statement also matter.
KEY = (
    ("S", ("F3 F4",)),
    ("R", ("F3 M4",)),
    ("R", ("F2 F3",)),
    ("U", ("M1 M2",)),
    ("S", ("M1 M2",)),
    ("S", ("C1 C2",)),
    ("U", ("F3 M4", "F4 M4")),
    ("R", ("M6",)),
    ("U", ("M1 M2",)),
    ("U", ("F3 M4", "F3 M6", "F3 F4")),
)
REPORT = (2, 4)


def question(card, *, hint=False):
    rows = {item["ref"]: item["printed"] for item in card["events"]}
    wait = card["citations"]["home"]["claimed_delay_ms"]
    if not (
        rows["F2"] < rows["F3"] < rows["M4"] < rows["F3"] + wait - 1
        and card["citations"]["order"]["home_specified"] is False
        and not card["scope"]["shared_rpc_id"]
        and not card["scope"]["clock_offsets_known"]
    ):
        raise ValueError("not the expected evidence scope")
    claims = [
        f"F3 到 F4 的前端用时约 {rows['F4'] - rows['F3']:.3f} 毫秒。",
        f"按展示的打印值，F3 开始后直到约 {wait} 毫秒时才出现第一条支持币种查询。",
        "F1 至 F2 的下单请求与 F3 至 F4 的首页请求执行区间有重叠。",
        "M1 至 M2 期间，下单和某一笔未指明的首页请求都在等待货币服务。",
        f"M1、M2 两次换汇成功日志的打印间隔约 {rows['M2'] - rows['M1']:.3f} 毫秒。",
        f"C1 至 C2 的打印间隔约 {rows['C2'] - rows['C1']:.3f} 毫秒。",
        "M4 这次支持币种查询属于 F3 的首页请求。",
        "M6 的事件类型是支持币种查询。",
        "货币服务进程在 M1 至 M2 之间一直处于停顿状态。",
        f"F3 这笔首页的支持币种 RPC 实际等待了约 {wait} 毫秒。",
    ]
    return {
        "rules": RULES,
        "events": card["events"],
        "scope": card["scope"],
        "unit": card["unit"],
        "statements": claims,
        **({"hint": HINT} if hint else {}),
    }


def evaluate(task, answers):
    if type(answers) is not list or len(answers) != len(KEY):
        raise ValueError("incomplete review")
    allowed = {e["ref"] for e in task["events"]}
    results = []
    for n, (item, (expected, accepted)) in enumerate(zip(answers, KEY, strict=True), 1):
        if (
            type(item) is not list
            or len(item) != 2
            or item[0] not in ("S", "R", "U")
            or type(item[1]) is not list
            or not 1 <= len(item[1]) <= 4
            or not all(type(v) is str and v in allowed for v in item[1])
            or len(item[1]) != len(set(item[1]))
        ):
            raise ValueError("invalid review")
        hits = any(set(w.split()) <= set(item[1]) for w in accepted)
        results.append(
            {"index": n, "category": item[0], "correct": item[0] == expected, "includes_anchors": hits}
        )
    return {
        "items": results,
        "categories": sum(r["correct"] for r in results),
        "with_anchors": sum(r["correct"] and r["includes_anchors"] for r in results),
        "report_correct": sum(r["correct"] for r in results if r["index"] in REPORT),
        "changed_valid": sum(not r["correct"] for r in results if KEY[r["index"] - 1][0] == "S"),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--hint", action="store_true")
    parser.add_argument("--grade", type=Path)
    args = parser.parse_args()
    try:
        task = question(currency_card.collect(), hint=args.hint)
        value = task
        if args.grade is not None:
            if args.grade.stat().st_size > 8192:
                raise ValueError("unexpected review size")
            value = evaluate(task, holmes_io.parse_json(holmes_io.read_payload(args.grade)))
        print(json.dumps(value, ensure_ascii=True, allow_nan=False))
    except (
        OSError,
        ValueError,
        TypeError,
        IndexError,
        KeyError,
        AttributeError,
        OverflowError,
        RecursionError,
    ):
        parser.exit(2, "Cannot verify the review or observations.\n")


if __name__ == "__main__":
    main()
