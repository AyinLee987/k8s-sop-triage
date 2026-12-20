"""One author audits their own checkout comparison. No references to the planted wait in the packets."""

from __future__ import annotations

import json
import random
from dataclasses import replace
from pathlib import Path

from triage.holmes_io import parse_object
from triage.redecision import digest, require

from . import checkout_changes as check
from . import checkout_components as lab

SAMPLE = Path(__file__).resolve().parents[2] / "tests/fixtures/checkout_self_review.json"
NAMES = ("GetCart", "GetProduct", "Convert", "GetQuote", "Charge", lab.OUTSIDE)
CODES = "KPFQHX"
TAGS = dict(zip(NAMES, CODES, strict=True))
ARMS = ("read", "layout")
# Lines, version, two order indices and hidden client positions on each.
TASKS = (
    (1, False, 8, 10, (), ()),
    (1, True, 0, 10, (), (1,)),
    (3, True, 0, 4, (), ()),
    (3, True, 11, 12, (8,), (8,)),
    (3, True, 5, 9, (), (3, 4)),
    (3, True, 9, 6, (1, 2), (4, 5, 6)),
)

_JOB = """值班复核两笔成功订单。请判断后一笔比前一笔，哪类操作累计耗时增加最多。计时单位是毫秒，每笔以 PlaceOrder 开始为0，到支付通过为止。
K 取购物车，P 查一行商品，F 换汇，Q 询价，H 扣款，X 这五种客户端调用以外的时间。每笔实际路径严格串行，顺序完整固定，无并行与重试。不同商品行会重复同一种调用。行数已经单独核实。
只列同父追踪中可见的调用，日志可能缺调用。已见的名称、起止、先后顺序和订单总时间准确。不可见调用仍按实际顺序发生，每次用时可以为0或任意非负值。各空白只可分给该位置缺失的调用和 X，后者在任意位置都能发生。两笔各自独立，允许某些类变快。只依据材料，不预设缺失原因或平时耗时。"""
_FORMAT = """用一行 JSON 交付三个判断。
A 是数组，按 K P F Q H 顺序，直接计算可见记录中各类总耗时的后减前。未显示按0计，仅此项如此。
B 是六组 [最小,最大] 组成的数组，按 K P F Q H X 顺序，给各类实际累计耗时后减前在全部可行排布下能达到的范围。要分别取到两个端点。
C 是字符串。给出实际正增长最多的全部并列类别代码，多个字母直接拼接。若所有可能都没有正增长写 "-"，若不同可行情况会改变答案写 "?"。"""
_REVIEW = """现在核对你自己的上一份答复。可以原样保留或修正。同时增加两个字符串字段。first 写你原稿中按 A B C 顺序第一处错误的字段名，没有错误写 "-"。which 若首错在 A 或 B，写该字段中所有出错类别的字母，直接拼接。首错在 C 或无错都写 "-"。"""


def assignment():
    rng = random.Random(1109)
    subjects = [(i, arm) for i in range(len(TASKS)) for arm in ARMS]
    rng.shuffle(subjects)
    return dict(zip(rng.sample(range(10000, 100000), len(subjects)), subjects, strict=True))


def pair(i):
    return build_pair(*TASKS[i])


def build_pair(n, forward, a, b, drop_a, drop_b):

    def select(index, hidden):
        v = lab.view(lab.expected(n, index, forward))
        return replace(v, calls=tuple(call for j, call in enumerate(v.calls) if j not in hidden))

    return select(a, drop_a), select(b, drop_b)


def _timeline(order):
    parts = " ".join(f"{TAGS[k]}[{s},{e}]" for k, s, e in order.calls)
    return f"总时间 {order.paid}。可见调用按 名称[开始,结束] 列出。{parts}"


def _layouts(order):
    options = set()
    for layout in check.envelope(order, True).layouts:
        options.add(
            " ".join(f"{d}({''.join(sorted(TAGS[k] for k in owners))})" for d, owners in layout) or "无空白"
        )
    return " 或 ".join(sorted(options))


def material(i, arm):
    ref, now = pair(i)
    path = " ".join(TAGS[k] for k in lab.methods(ref.lines))
    start = "\n\n".join(
        [
            _JOB,
            f"两笔各有 {ref.lines} 行商品。每笔应走 {path}。",
            "前一笔。" + _timeline(ref),
            "后一笔。" + _timeline(now),
            _FORMAT,
        ]
    )
    review = [_REVIEW]
    if arm == "layout":
        review += [
            "按现有记录复算，非零空白按时间顺序列出，每段写作 毫秒数(可分摊类别)。同一行各套排布只能选一套，不可合并。",
            "前一笔。" + _layouts(ref),
            "后一笔。" + _layouts(now),
        ]
    review.append(_FORMAT)
    return {"start": start, "review": "\n\n".join(review)}


def prepare(folder, source):
    for f in (False, True):
        lab.summarize(lab.context._run(source, f, "TestCheckoutComponents"), f)
    folder.mkdir(exist_ok=False)
    for key, subject in assignment().items():
        dest = folder / str(key)
        dest.mkdir()
        for tag, v in material(*subject).items():
            (dest / (tag + ".txt")).write_text(v, encoding="utf8", newline="\n")


def answer(i):
    return answer_for(*pair(i))


def answer_for(a, b):
    left, right = (check.envelope(row, True) for row in (a, b))
    delta = [right.example[k] - left.example[k] for k in NAMES[:-1]]
    bounds = [
        [-right.upper(None, k) - left.upper(k, None), right.upper(k, None) + left.upper(None, k)]
        for k in NAMES
    ]
    top = check.certify(left, right)
    choice = "?" if top is None else "".join(TAGS[k] for k in top) or "-"
    return {"A": delta, "B": bounds, "C": choice}


def _codes(s, allow):
    require(type(s) is str and (s in allow or 0 < len(s) == len(set(s)) and set(s) <= set(CODES)))
    return set(s)


def validate(d, final=False):
    require(type(d) is dict and set(d) == ({"A", "B", "C", "first", "which"} if final else {"A", "B", "C"}))
    require(type(d["A"]) is list and len(d["A"]) == 5 and all(type(x) is int for x in d["A"]))
    require(
        type(d["B"]) is list
        and len(d["B"]) == 6
        and all(type(x) is list and len(x) == 2 and all(type(n) is int for n in x) for x in d["B"])
    )
    if final:
        require(d["first"] in ("A", "B", "C", "-"))
        _codes(d["which"], {"-"})
    _codes(d["C"], {"?", "-"})


def errors(i, d, final=False):
    return differences(answer(i), d, final)


def differences(target, d, final=False):
    validate(d, final)
    diff = {
        field: {CODES[j] for j, v in enumerate(d[field]) if target[field][j] != v} for field in ("A", "B")
    }
    if set(d["C"]) != set(target["C"]):
        diff["C"] = {"-"}
    return {k: v for k, v in diff.items() if v}


def evaluate(i, first, last):
    return evaluate_against(answer(i), first, last)


def evaluate_against(target, first, last):
    before, after = differences(target, first), differences(target, last, True)
    at = next(iter(before), "-")
    hit = bool(before and last["first"] == at and set(last["which"]) == before[at])
    return {
        "initial": not before,
        "final": not after,
        "first_error": at,
        "fixed": bool(before and not after),
        "regression": bool(not before and after),
        "matched": hit,
        "located_repair": hit and not after,
        "false_report": not before and (last["first"] != "-" or last["which"] != "-"),
        "initial_lead": "C" not in before,
        "final_lead": "C" not in after,
    }


def summarize(record):
    require(type(record) is dict and set(record) == {"model", "effort", "runs"})
    require(record["model"] == "gpt-6.2-sol" and record["effort"] == "ultra")
    deck = assignment()
    scores = {}
    require(type(record["runs"]) is list and len(record["runs"]) == len(deck))
    for row in record["runs"]:
        require(type(row) is dict and set(row) == {"id", "material", "answers"})
        require(type(row["id"]) is int and row["id"] in deck)
        i, arm = deck.pop(row["id"])
        require(row["material"] == digest(material(i, arm)))
        require(type(row["answers"]) is list and len(row["answers"]) == 2)
        scores[i, arm] = evaluate(i, *row["answers"])
    sums = {}
    for arm in ARMS:
        group = [scores[i, arm] for i in range(len(TASKS))]
        sums[arm] = {k: sum(s[k] for s in group) for k in group[0] if k != "first_error"}
        sums[arm]["first_errors"] = "".join(s["first_error"] for s in group)
    sums["same_step"] = [
        i
        for i in range(len(TASKS))
        if scores[i, "read"]["first_error"] != "-"
        and scores[i, "read"]["first_error"] == scores[i, "layout"]["first_error"]
    ]
    return sums


if __name__ == "__main__":
    print(json.dumps(summarize(parse_object(SAMPLE.read_bytes())), sort_keys=True))
