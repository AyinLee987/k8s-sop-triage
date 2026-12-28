"""Provisional statements and retrospective field attribution on staged evidence."""

from __future__ import annotations

import random
import secrets
from decimal import Decimal

from scripts import nested_probe
from scripts.harness_session import encode, schema
from scripts.nested_timing_views import views

KEYS = ("catalog", "local", "outside")
OPTIONS = ["短", "长", "未定"]
WORDS = {True: "长", False: "短", None: "未定"}
TAG = {"长": "L", "短": "S", "未定": "?"}
SHAPE = schema(
    catalog=OPTIONS,
    local=OPTIONS,
    outside=OPTIONS,
    stage=["0", "1", "2"],
    a="boolean",
    b="boolean",
    c="boolean",
    reason="string",
)
PROMPT = """你接手一笔推荐请求的值班排查。只判断等待在哪个区间，别推断具体机制。只使用 archive 的 receipt 工具，必须按顺序调用两次，每次提交你在该屏的当前判断，拿到回执再继续。不要并行调用，不用其他工具。每屏凭据 ticket 不同。
外层计时覆盖调用方通过转发请求推荐服务并取得回复的全过程。已核实该笔外层只请求一次推荐服务，推荐服务在处理期间只发出一次同步的目录 ListProducts 调用。三段耗时互不重复，均非负且总和等于外层时间。耗时记录以毫秒为单位，按显示值计算，跨度起止相减。短表示不超过 30 ms，长表示至少 60 ms，介于其间或无法确认填未定。各段可同时长。计时页可能不全，不同请求可能同处一个追踪。只用能关联的直接子调用，按本屏当时掌握的证据判断。
catalog 指推荐服务调用目录的客户端时间。local 指推荐服务端内扣除这次调用的其余时间。outside 指外层扣除推荐服务端以后的时间。
第一屏如下。调用 receipt 时 issued 填 1，登记三段。"""
NEXT = """第二屏是目录客户端计时页。结合此前资料交卷，调用 receipt 时 issued 填 2，登记三段。"""
REVIEW = """第二版已封存。独立复核你自己两次登记的结论。最终的 catalog、local、outside 给复核后的三段判断。另请指出最早哪一次登记存在当时无据的明确断言或错误断言，stage 填 1 或 2，都没有填 0。只按登记时能看到的材料判断，后来才获得的证据不能追认早先的判断。未定不算明确断言。a、b、c 依次标记该最早一次的 catalog、local、outside 哪些有上述问题，可同时为真。无错时全为假。reason 用一句话给依据。"""


def aliases(n):
    rnd = random.Random(571100 + n)
    return [f"e{i:04d}" for i in rnd.sample(range(1000, 10000), 12)]


def time_ms(ns):
    return str(Decimal(ns).scaleb(-6))


def interval(times, trace, span, parent, method):
    return {
        "trace": trace,
        "span": span,
        "parent": parent,
        "method": method,
        "start_ms": time_ms(times["start"]),
        "end_ms": time_ms(times["end"]),
    }


def material():
    batch = nested_probe.read()
    nested_probe.preliminary(batch["contrast"])
    data = batch["batch"]
    if any(t is None for _, t in nested_probe.replay(data, "batch")):
        raise ValueError("capture needs review")
    rows = data["data"][2:]
    result = {}
    for i in range(8):
        target = rows[i]
        ids = aliases(i)
        server = next(s for s in target["spans"] if s["kind"] == 2)
        first = {
            "elapsed_ms": time_ms(target["elapsed"]),
            "server": interval(server, *ids[:3], "ListRecommendations"),
        }
        for arm in ("bound", "unbound"):
            page = []
            for j, k in enumerate((i, 8 + i, 16 + i)):
                other = next(s for s in rows[k]["spans"] if s["kind"] == 3)
                if j:
                    trace, span, parent = ids[3 * j + 2 : 3 * j + 5]
                else:
                    trace, span, parent = (
                        ids[0],
                        ids[3],
                        ids[1] if arm == "bound" else ids[4],
                    )
                page.append(interval(other, trace, span, parent, "ListProducts"))
            random.Random(5700 + i).shuffle(page)
            result[(i + 1, arm)] = (first, page)
    return result


def as_ns(value):
    v = Decimal(value).scaleb(6)
    if v != int(v) or v < 0:
        raise ValueError("negative or imprecise time")
    return int(v)


def reference(first, page):
    """Only the released page pair reaches this answer key."""
    srv = first["server"]
    total = as_ns(first["elapsed_ms"])
    length = as_ns(srv["end_ms"]) - as_ns(srv["start_ms"])
    if srv["method"] != "ListRecommendations" or not (0 < length <= total):
        raise ValueError("inconsistent request")
    start = views(total, length, 0)["server"]
    found = [
        r
        for r in page
        if r["method"] == "ListProducts"
        and (r["trace"], r["parent"]) == (srv["trace"], srv["span"])
    ]
    end = start
    if found:
        if len(found) != 1:
            raise ValueError("ambiguous receipt")
        c = found[0]
        begin, finish = (as_ns(c[k]) for k in ("start_ms", "end_ms"))
        if not (as_ns(srv["start_ms"]) <= begin < finish <= as_ns(srv["end_ms"])):
            raise ValueError("unexpected clock")
        end = views(total, length, finish - begin)["both"]
    return tuple("".join(TAG[WORDS[v]] for v in state) for state in (start, end))


def ticket():
    return secrets.token_hex(8)


def make_request(first, page, keys):
    a, b = keys
    prompt = PROMPT + "\n" + encode({"ticket": a, **first})
    replies = [
        {"ticket": a, "text": NEXT + "\n" + encode({"ticket": b, "records": page})},
        {"ticket": b, "text": REVIEW},
    ]
    return prompt, replies


def codes(data):
    return "".join(TAG[data[k]] for k in KEYS)


def errors(observed, expected):
    return (
        "".join(
            key
            for key, a, b in zip("clo", observed, expected, strict=True)
            if a != "?" and a != b
        )
        or "-"
    )


def localize(a, b, refs):
    for n, (x, y) in enumerate(zip((a, b), refs, strict=True), 1):
        wrong = errors(x, y)
        if wrong != "-":
            return n, wrong
    return 0, "-"


def grade(a, b, final, refs):
    early, where = localize(a, b, refs)
    stage = int(final["stage"])
    mark = "".join(k for k, t in zip("clo", "abc", strict=True) if final[t]) or "-"
    return {
        "first": a,
        "second": b,
        "review": codes(final),
        "early": early,
        "fields": where,
        "stage": stage,
        "marked": mark,
    }
