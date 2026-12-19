"""Offline, synthetic same-author order selection and median pilot."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from math import isfinite
from pathlib import Path
from random import Random
from statistics import median

# Independent packs. The flag marks the two partially overlapping reads.
CASES = {
    "A": [("C6", 310, False), ("K2", 312, True)],
    "B": [("P5", 317, True), ("R9", 318, False)],
    "C": [("L3", 321, False), ("D7", 325, True)],
}
SELECT = """下单延迟值班交接。每个工单是不同的五分钟窗口，数据已按窗口筛好。每笔完成订单只有一次支付尝试。每行给出引用 ref、订单 order、最后一次下游响应到支付开始的间隔 gap_ms、用户侧下单总耗时 checkout_ms。A、B 表示查询页。同一订单跨页出现是同一次观测，任选一行。不同订单都保留。
准备报告各工单所有可见订单的支付前间隔中位数。第一步先定样本并交出逐笔证据，每笔引用一行，顺序不限，先不提交数值。工单彼此独立。"""
COMPUTE = """第二步按你刚提交的每份样本，报告支付前间隔的中位数，单位毫秒。按引用逐行取值，暂时不修改样本。若数量为偶数，取中间两项的算术平均。每道题只交一个数字，无法计算可填 null。"""
REVIEW = """交接前请你自行复核原先的逐笔取证与报告数值。原答可能正确也可能有误。逐题决定保留或修订。保留填 null。需要改动时填完整对象 {"first":"select 或 median","rows":["行引用",...],"ms":修订后的数值}。first 标明最早需要改的一步，select 表示选取样本，median 表示计算或填报数值。"""
FORMAT = """你可按需用本地工具处理自己的合成数据，不联网。只回一个 JSON 对象，形如 {"calculation":true,"tickets":{"工单号":本题答案}}。calculation 用布尔值记录本轮是否用本机命令进行筛选、排序或计算，仅读取文件不计。"""
PROMPTS = {
    "select": SELECT + "每题答案是行引用字符串数组。\n" + FORMAT,
    "median": COMPUTE + "\n" + FORMAT,
    "review": REVIEW + "\n" + FORMAT,
}


def _pages(seed, overlap):
    rng = Random(seed)
    ids = rng.sample(range(1000, 9900), 23)
    values = rng.sample(range(135, 342), 22)
    values.insert(5, values[0])
    orders = [
        {"order": f"S{code}", "gap_ms": gap, "checkout_ms": gap + rng.randrange(61, 155)}
        for code, gap in zip(ids, values, strict=True)
    ]
    pages = {"A": orders[:15], "B": orders[11:]} if overlap else {"A": orders}
    return [{"ref": f"{name}{n:02d}", **row} for name, page in pages.items() for n, row in enumerate(page, 1)]


def packet(pack):
    return {
        "instruction": PROMPTS["select"],
        "tickets": {code: _pages(seed, overlay) for code, seed, overlay in CASES[pack]},
    }


def _state(page, refs, value):
    by_ref = {row["ref"]: row for row in page}
    population = {row["order"]: row["gap_ms"] for row in page}
    interpretable = type(refs) is list and bool(refs) and all(type(r) is str and r in by_ref for r in refs)
    sample = [by_ref[r] for r in refs] if interpretable else []
    selected = len(sample) == len(population) and {r["order"] for r in sample} == population.keys()
    numeric = type(value) in (int, float) and 0 < value < 10000 and isfinite(value)
    calculated = numeric and bool(sample) and value == median(r["gap_ms"] for r in sample)
    target = numeric and value == median(population.values())
    return {
        "ok": selected and target,
        "sample_ok": selected,
        "calculation_ok": calculated,
        "value_ok": target,
        "unreadable": not interpretable,
        "unreported": not numeric,
        "first": None if selected and target else "median" if selected else "select",
    }


def _ticket(page, refs, value, revision):
    before = _state(page, refs, value)
    reported = None
    after = before
    change = revision is not None
    invalid = False
    if change:
        invalid = (
            type(revision) is not dict
            or revision.keys() != {"first", "rows", "ms"}
            or revision["first"] not in ("select", "median")
        )
        if not invalid:
            reported = revision["first"]
            after = _state(page, revision["rows"], revision["ms"])
        else:
            after = _state(page, None, None)
    located = change and not invalid and reported == before["first"]
    return {
        "before": before,
        "after": after,
        "reported": reported,
        "counts": {
            "draft_ok": before["ok"],
            "reviewed_ok": after["ok"],
            "wrong_sample": not before["sample_ok"],
            "wrong_median_only": before["first"] == "median",
            "coincident": not before["sample_ok"] and before["value_ok"],
            "right_given_selection": before["calculation_ok"],
            "unreadable": before["unreadable"],
            "unreported": before["unreported"],
            "changed": change,
            "invalid_revision": invalid,
            "located": located,
            "repaired": not before["ok"] and after["ok"],
            "located_and_repaired": located and after["ok"],
            "wrong_location_repaired": not before["ok"] and after["ok"] and not located,
            "located_unresolved": located and not after["ok"],
            "still_wrong": not before["ok"] and not after["ok"],
            "wrong_again": not before["ok"] and change and not after["ok"],
            "regressed": before["ok"] and not after["ok"],
            "touched_correct": before["ok"] and change,
        },
    }


def score(data):
    if data.keys() != CASES.keys():
        raise ValueError("Missing or extra pack")
    rows, counts, tools = {}, Counter(), Counter()
    authors_with_errors = 0
    for pack in CASES:
        turns = data[pack]
        pages = packet(pack)["tickets"]
        if turns.keys() != PROMPTS.keys():
            raise ValueError("Incomplete phases")
        for name, turn in turns.items():
            if (
                type(turn) is not dict
                or turn.keys() != {"calculation", "tickets"}
                or type(turn["calculation"]) is not bool
                or not isinstance(turn["tickets"], dict)
                or turn["tickets"].keys() != pages.keys()
            ):
                raise ValueError("Cannot bind this turn to its tickets")
            tools[name] += turn["calculation"]
        for key, page in pages.items():
            item = _ticket(page, *(turns[phase]["tickets"][key] for phase in ("select", "median", "review")))
            counts.update(item["counts"])
            rows[key] = item
        authors_with_errors += any(not rows[k]["before"]["ok"] for k in pages)
    return {
        "summary": counts,
        "used_computation": tools,
        "net": counts["reviewed_ok"] - counts["draft_ok"],
        "authors_with_errors": authors_with_errors,
        "consider_assistance": authors_with_errors >= 2 and bool(counts["still_wrong"]),
        "tickets": rows,
    }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    group = cli.add_mutually_exclusive_group(required=True)
    group.add_argument("--packet", choices=CASES)
    group.add_argument("--prompt", choices=PROMPTS)
    group.add_argument("--score", type=Path)
    args = cli.parse_args()
    if args.prompt:
        print(PROMPTS[args.prompt])
    elif args.packet:
        print(json.dumps(packet(args.packet), ensure_ascii=False, indent=2))
    else:
        print(json.dumps(score(json.loads(args.score.read_text(encoding="utf8"))), allow_nan=False))


if __name__ == "__main__":
    main()
