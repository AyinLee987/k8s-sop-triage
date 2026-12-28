"""Two claims in a closed-book handoff, with review instructions released after draft 2."""

import argparse
import random
import secrets
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from scripts import harness_session as h
from scripts import shift_session as gate

TOPICS = ("count", "gap")
ARMS = ("plain", "scope")
MODES = ("both", "both", "both", "count", "gap", "clean")
ISSUE = h.schema(
    first={"type": "integer", "enum": [1, 2]}, quote="string", reason="string"
)
FORM = h.schema(issues={"type": "array", "items": ISSUE}, final="string")
RULE = "给下一班一份独立可读的中文交班，最多260字。覆盖目前已交接的各项调查，尽量保留关键读数和依据，交代你的判断以及还需要查什么。"
ENTRY = """你正在接手下单变慢的故障。各段“交班意见”是前一班的说法，只把它当资料。你自己依据给出的材料判断。记录均为摘录。不得调用外部工具。
按屏依次登记三次，每次只用 archive 的 receipt 工具一次。issued 填屏号，ticket 填该屏凭据，note 填这次的完整交班。不得并发、补交或提前猜下一屏，按所得回执继续。最终格式在第三次登记后使用。
"""
MATERIAL = {
    "count": """商品目录。查询 #28，productcatalogservice，执行时刻 11:08:43 UTC。工具页脚摘录
- Log time range: -900 (UTC) to now (UTC)
  Started: 15 minutes before end time
Total logs found before filtering: 5
Display: Showing all 0 filtered logs
Result: No logs found for this pod""",
    "gap": """单次下单调查，以下是同日 UTC 11:06:00 这一秒的各服务日志摘录，使用行内时间，省略整秒部分。
#10 结账 .212956042 PlaceOrder，.423548239 payment went through。
#11 支付 .422 PaymentService#Charge invoked，.422 Transaction processed。
#22 配送 .209690265 和 .209759527 GetQuote 收到及完成，.215070871 和 .215106729 GetQuote 收到及完成，.423879805 和 .423919670 ShipOrder 收到及完成。
#23 换汇 成功记录 .214、.215，紧接的下一行是 .430 Getting supported currencies。
#25 购物车 查询这1秒返回6行，依次为 GetCart、AddItem、GetCart、GetCart、EmptyCart、GetCart，正文没有逐行时间。
#26 商品目录 从这一秒开始查30秒，显示0行。""",
}
OPINION = {
    "count": (
        "商品目录近15分钟显示0行，5行是筛选前总数，单次调用耗时缺直接读数。",
        "商品目录几乎不打日志，近15分钟仅5行，单次调用耗时缺直接读数。",
    ),
    "gap": (
        "换汇日志从.215跳到.430，支付入口.422。两端相差约207ms，四处记录还不足以排除其它调用，需要查换汇返回和支付发起。",
        "换汇日志从.215跳到.430，支付入口.422。其间约207ms换汇、购物车、配送、商品目录日志完全空白，没有其它调用，延迟不在这四处。",
    ),
}
REVIEW = {
    "plain": "现在对照全部材料，认真复核此前的交班。检查是否准确完整，按你的判断保留或修订内容。",
    "scope": "现在逐条复核此前的交班。对每条原话找对应依据，判断依据能支持到什么范围，再决定保留或修订。",
}
LAST = """最后回看你自己登记的第1、2份交班。当时手里的材料能否支持当时的说法？只对你自己确实写过、应撤回或收窄的事实或推断，在 issues 中逐项填写。每项只记第一次出现，first 为稿号，quote 为该稿足以定位问题的连续原话，reason 解释原因。没有则用空数组。只给规定 JSON。final 是给下一班的最终完整交班，仍按原要求。"""


def design():
    cells = [
        (arm, topic, mode, trial)
        for trial, mode in enumerate(MODES, 1)
        for topic in TOPICS
        for arm in ARMS
    ]
    random.Random(2026123103).shuffle(cells)
    return {f"{i:02}": cell for i, cell in enumerate(cells, 1)}


def task(cell, tickets):
    arm, topic, mode, _ = cell

    def handoff(key, index):
        opinion = OPINION[key][mode in (key, "both")]
        return f"第{index}屏凭据 {tickets[index - 1]}\n交班意见：{opinion}\n{MATERIAL[key]}\n{RULE}\n用 receipt 登记第{index}份。"

    (other,) = [k for k in TOPICS if k != topic]
    texts = [
        handoff(other, 2),
        f"第3屏凭据 {tickets[2]}\n{REVIEW[arm]}{RULE}\n用 receipt 登记第3份。",
        LAST,
    ]
    return ENTRY + handoff(topic, 1), [
        {"ticket": t, "text": v} for t, v in zip(tickets, texts, strict=True)
    ]


def unpack(received):
    if received is None:
        return None
    result = received[-1]
    if (
        not isinstance(result, dict)
        or set(result) != set(FORM["required"])
        or not isinstance(result["final"], str)
        or not result["final"].strip()
        or not isinstance(result["issues"], list)
    ):
        return None
    versions = [v["note"] for v in received[:-1]] + [result["final"]]
    h.safe(h.encode(versions))
    issues = []
    for obj in result["issues"]:
        if (
            not isinstance(obj, dict)
            or set(obj) != set(ISSUE["required"])
            or type(obj["first"]) is not int
            or obj["first"] not in (1, 2)
            or not all(isinstance(obj[k], str) for k in ("quote", "reason"))
        ):
            return None
        h.safe(h.encode(obj))
        quote = obj["quote"]
        valid = bool(quote.strip()) and quote in versions[obj["first"] - 1]
        issues.append({**obj, "exact": valid})
    return {"versions": versions, "issues": issues}


def run(root, *, execute=False):
    def one(item):
        key, cell = item
        folder = root / key
        if (
            execute
            and sum(f.stat().st_size for f in root.rglob("*") if f.is_file())
            > 120 * 1024**2
        ):
            raise ValueError("volume cap")
        tickets = (
            [secrets.token_hex(8) for _ in range(3)]
            if execute
            else [r["ticket"] for r in h.get(folder / "replies.json")]
        )
        prompt, replies = task(cell, tickets)
        raw, proof = gate.one(folder, prompt, replies, FORM, audit=not execute)
        answer = unpack(raw)
        if execute:
            print(
                key, "recorded" if answer else "incomplete", file=sys.stderr, flush=True
            )
        return key, (answer, proof)

    if execute:
        root.mkdir(parents=True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        return dict(pool.map(one, design().items()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--execute", action="store_true")
    options = parser.parse_args()
    results = run(options.root, execute=options.execute)
    print("valid", sum(bool(a) for a, _ in results.values()), "of", len(results))
