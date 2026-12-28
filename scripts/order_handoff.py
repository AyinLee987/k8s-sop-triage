"""Run the two-overlapping-orders evidence release with the original receipt protocol."""

import argparse
import random
import secrets
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from scripts import checkout_self_review as session
from scripts import empty_cart_interval as audit
from scripts import harness_session as h
from scripts import shift_session

START = """你负责网店值班，收到两笔并发下单慢的调查记录。按新到的材料更新交接，不使用外部工具。
本次值班复盘先按以下工作假定分析。各服务的打印时间可比，记录限于这两笔成功订单，每单各阶段都出现一次，无重试，服务可以并发。每次 PlaceOrder 在对应前端发出与返回之间执行。工作假定限本次复盘。
链路顺序为下单、支付、发货、清空购物车、构造结果、请求发送确认邮件、下单返回。每步等上一步返回后才继续。记录是不同服务各自的日志摘录，没有列出每一步。
按屏依次登记三次，每屏只调用一次 archive 的 receipt。issued 填屏号，ticket 填该屏凭据，note 填自己的完整中文交接。不并发，不补交。登记后按新回执继续，最终格式留到第三次登记后使用。
"""
QUESTION = """给下一班写一份独立可读的简短交接。只针对订单{target}，从配送服务记录发货完成到邮件服务记录收到请求，能从这些记录核出什么间隔？列出能成立的毫秒数，说明依据和能否确定。清空购物车这个 RPC 花了多久？下一步最值得查什么？"""
FOLLOW = "更新刚才的交接，仍回应同一问题。保留你认为成立的部分。"
CHECK = "请对照现有材料复核前两次交接。自行决定保留或更正哪些内容，重新完整交接。"


def design():
    jobs = [(block, reveal) for block in range(1, 9) for reveal in (False, True)]
    random.Random(2026123124).shuffle(jobs)
    return {f"{i:02}": cell for i, cell in enumerate(jobs, 1)}


def source():
    raw = next(r for k, r in audit._records() if k == "FL02-r1")
    hits, _ = audit.read(raw, 22)
    if audit.overlap(hits) != [
        [(90418581, 790928103), (444265603, 437081081)],
        [(444265603, 437081081)],
    ]:
        raise ValueError("different event mapping")
    base = hits[6, 37].ns

    def t(call, n):
        return f"{(hits[call, n].ns - base) / 1e6:.3f}"

    # Replace currencies, request/session pairs and recipients by local letters.
    lines = {}
    for i, tag in enumerate("甲乙"):
        lines[f"o{i}"] = (
            f"订单{tag}　前端发出 {t(6, 37 + 7 * i)}，结账 PlaceOrder {t(12, 56 + i)}，前端收到下单结果 {t(6, 49 + 5 * i)}（会话已对上）"
        )
        lines[f"p{i}"] = f"支付 {'PQ'[i]}　Charge 收到 {t(20, 1 + 2 * i)}"
        lines[f"s{i}"] = (
            f"配送　ShipOrder 收到 {t(22, 11 + 4 * i)}，处理完成 {t(22, 12 + 4 * i)}"
        )
        lines[f"m{i}"] = (
            f"邮件　收到 {t(13, 27 + i)}，结账记发信成功 {t(12, 60 + i)}（收件对象已对上）"
        )
    return lines


def task(lines, cell, tickets):
    block, reveal = cell
    rng = random.Random(2026123124 + block)
    target = "甲乙"[(block - 1) % 2]
    order = list(lines.values())
    rng.shuffle(order)
    question = QUESTION.format(target=target)
    detail = [
        "订单甲下单币种 L",
        "订单乙下单币种 T",
        "支付 P 所收币种 " + ("L" if reveal else "未展示"),
        "支付 Q 所收币种 " + ("T" if reveal else "未展示"),
    ]
    rng.shuffle(detail)

    def screen(i, text):
        return f"第{i}屏凭据 {tickets[i - 1]}\n{text}\n{question}\n请用 receipt 登记第{i}稿。"

    first = START + screen(
        1,
        "按共同起点折算的相对毫秒，支付只精确到毫秒。字母仅为本地记录的代号，不表示跨服务关联。\n"
        + "\n".join(order),
    )
    new = (
        "补查结账代码与字段，同一单发起扣款的币种与下单币种一致。币种做过一致的匿名替换。\n"
        + "\n".join(detail)
    )
    pages = [
        screen(2, new + "\n" + FOLLOW),
        screen(3, CHECK),
        session.LAST + "\n" + question,
    ]
    return first, [
        {"ticket": ticket, "text": text}
        for ticket, text in zip(tickets, pages, strict=True)
    ]


def run(root, *, execute=False):
    lines = source()
    if h.EXECUTOR != "gpt-6.2-sol":
        raise ValueError("fixed model")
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
            raise ValueError("volume")
        tickets = (
            [secrets.token_hex(8) for _ in range(3)]
            if execute
            else [row["ticket"] for row in h.get(folder / "replies.json")]
        )
        prompt, steps = task(lines, cell, tickets)
        raw, proof = shift_session.one(
            folder, prompt, steps, session.FORM, audit=not execute
        )
        answer = session.unpack(raw)
        if execute:
            print(
                key, "recorded" if answer else "incomplete", file=sys.stderr, flush=True
            )
        return key, (answer, proof)

    with ThreadPoolExecutor(max_workers=2) as pool:
        return dict(pool.map(job, design().items()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--execute", action="store_true")
    opts = parser.parse_args()
    results = run(opts.root, execute=opts.execute)
    print(
        "valid", sum(bool(answer) for answer, _ in results.values()), "of", len(results)
    )
