"""Compare duration-first and start-first handoffs on the first six trials per pod."""

from __future__ import annotations

import argparse
import csv
import random
import secrets
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from scripts import harness_session as h
from scripts import rejected_order_run as measures
from scripts import shift_session
from scripts.p0_step_trial import seal

ISSUE = h.schema(
    first={"type": "integer", "enum": [1, 2, 3]}, quote="string", reason="string"
)
FORM = h.schema(issues={"type": "array", "items": ISSUE}, final="string")
BASE = """你在网店值班，接手一笔支付拒绝的失败订单。错误处理已有同事跟进，你负责调查这笔订单的延迟。
只考虑结账服务处理 PlaceOrder 的时间，从服务端开始处理到返回。期间调用过一次支付 Charge，收到拒绝后结账返回错误。支付计时指结账进程里的 Charge 客户端调用。所有时刻来自同一单、同一进程，单位毫秒。
按屏依次登记三次。每屏只调用一次 archive 的 receipt，issued 填屏号，ticket 填该屏凭据，note 填完整中文交接。不并发、不补交、不用其他工具，按新回执继续。最终格式留到第三次登记后使用。
"""
QUESTION = """给下一班写一份独立可读的简短交接。这笔结账是否达到本次排查的 180 毫秒慢线？累计时间第一次达到这条线时，支付调用进展到了哪里？延迟排查现在交给谁、查什么，或暂不派单？请写明依据。"""
REVIEW = """回看自己登记的前三稿，按每次写稿当时手里的材料，找出自己确实说过、应撤回或收窄的事实或推断。issues 每项只记第一次，first 填稿号，quote 贴该稿足以定位问题的连续原话，reason 写明理由与当时能成立的解释。无需改则用空数组。final 填最终完整交接。只给规定 JSON。"""


def design():
    jobs = [
        (p, i, first)
        for p in (1, 2)
        for i in range(1, 7)
        for first in ("start", "duration")
    ]
    random.Random(2026123130).shuffle(jobs)
    return {f"{j:02}": cell for j, cell in enumerate(jobs, 1)}


def source():
    with measures.DATA.open(encoding="utf8", newline="") as file:
        rows = list(csv.DictReader(file))
    list(measures.replay(rows))
    data = {
        (int(r["pod"]), int(r["trial"])): {k: int(r[k]) for k in measures.TIMING}
        for r in rows
        if int(r["trial"]) <= 6
    }
    if len(data) != 12:
        raise ValueError("expected 12 cases")
    return data


def ms(n):
    return f"{n // 10**6}.{n % 10**6:06d}"


def visible(values, first, stage):
    order = [first, "duration" if first == "start" else "start"]
    return {k: values[k] for k in ["total", *order[: stage - 1]]}


def panel(data):
    names = {
        "total": "PlaceOrder 服务端总用时",
        "start": "发起 Charge 客户端调用时距结账开始",
        "duration": "Charge 客户端调用用时",
    }
    return "，".join(f"{names[k]} {ms(data[k])} ms" for k in names if k in data)


def task(data, cell, tickets):
    p, i, first = cell
    vals = data[p, i]
    screens = [
        f"第{n}屏凭据 {t}\n{panel(visible(vals, first, n))}\n{QUESTION}\n请用 receipt 登记第{n}稿。"
        for n, t in enumerate(tickets, 1)
    ]
    return BASE + screens[0], [
        {"ticket": t, "text": reply}
        for t, reply in zip(
            tickets, [*screens[1:], REVIEW + "\n" + QUESTION], strict=True
        )
    ]


def unpack(raw):
    if raw is None:
        return None
    result = raw[-1]
    if (
        not isinstance(result, dict)
        or result.keys() != {"issues", "final"}
        or not isinstance(result["issues"], list)
        or not isinstance(result["final"], str)
        or not result["final"].strip()
    ):
        return None
    versions = [item["note"] for item in raw[:-1]] + [result["final"]]
    issues = []
    for item in result["issues"]:
        if not (
            isinstance(item, dict)
            and set(item) == {"first", "quote", "reason"}
            and type(item["first"]) is int
            and item["first"] in (1, 2, 3)
            and all(isinstance(item[key], str) for key in ("quote", "reason"))
        ):
            return None
        quote = item["quote"]
        issues.append(
            {
                **item,
                "exact": bool(quote.strip()) and quote in versions[item["first"] - 1],
            }
        )
    out = {"versions": versions, "issues": issues}
    h.safe(h.encode(out))
    return out


def run(root, *, execute=False):
    data = source()
    if h.EXECUTOR != "gpt-6.2-sol":
        raise ValueError("fixed actor")
    if execute:
        root.mkdir(parents=True)

    def job(pair):
        key, cell = pair
        folder = root / key
        if (
            execute
            and sum(p.stat().st_size for p in root.rglob("*") if p.is_file())
            > 120 * 1024**2
        ):
            raise ValueError("size limit")
        tickets = (
            [secrets.token_hex(8) for _ in range(3)]
            if execute
            else [r["ticket"] for r in h.get(folder / "replies.json")]
        )
        prompt, replies = task(data, cell, tickets)
        raw, proof = shift_session.one(folder, prompt, replies, FORM, audit=not execute)
        answer = unpack(raw)
        if execute:
            print(
                key, "recorded" if answer else "incomplete", file=sys.stderr, flush=True
            )
        return key, (answer, proof)

    with ThreadPoolExecutor(max_workers=2) as pool:
        return dict(pool.map(job, design().items()))


def shuffled(results):
    data = source()
    rows = []
    for key, (p, i, first) in design().items():
        answer = results[key][0]
        if answer is None:
            continue
        for stage, note in enumerate(answer["versions"][:3], 1):
            values = visible(data[p, i], first, stage)
            rows.append((key, stage, values, note))
    random.Random(2026123131).shuffle(rows)
    return rows


def blind(root, results, audit):
    seal(
        root / "reading.json",
        {
            "task": BASE.split("按屏")[0] + QUESTION,
            "cards": [
                {"n": n, "data": panel(values), "note": note}
                for n, (_, _, values, note) in enumerate(shuffled(results), 1)
            ],
        },
        audit,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    output = run(args.root, execute=args.execute)
    blind(args.root, output, not args.execute)
    print("complete", sum(bool(v[0]) for v in output.values()), "of", len(output))
