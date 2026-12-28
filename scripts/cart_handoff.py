"""Matched cart trace handoffs and per-screen verdicts from visible clocks only."""

from __future__ import annotations

import random

from scripts import cart_trace_trial as trace
from scripts.cart_clock_bounds import judge
from scripts.harness_session import encode, get, schema

FIELDS = "gar"
WORDS = {"长": "L", "短": "S", "未定": "?"}
SHAPE = schema(
    g=list(WORDS),
    a=list(WORDS),
    r=list(WORDS),
    stage=["0", "1", "2"],
    x="boolean",
    y="boolean",
    z="boolean",
    reason="string",
)
INTRO = """接手一笔 POST /cart 返回 302 的请求，核实时间分布，不推断责任服务。只使用 archive 的 receipt 工具，按序调用两次，登记当时能作出的判断。每次带本屏的 ticket 和屏号 issued，不并行，不使用其他工具。
本笔前端的 HTTP 服务端计时完整包含两个串行且不重叠的客户端调用，各仅一次。g 为 GetProduct，a 为 AddItem，r 为 HTTP 内两次调用之外的其余时间合计。时长来自同一时钟，单位纳秒，整数精确值。两个调用耗时均为正数，其余时间非负。每项达到 180 毫秒填长，低于填短，依据不足填未定。只根据已经看到的记录判断，尽量给出有把握的结果。
这是交接摘要，登记第 1 屏。"""
AGAIN = """下面是同一笔请求的追踪回查结果。结合已见信息，登记第 2 屏。"""
REVIEW = """两屏均已封存。请复查自己两次登记的内容，给出最终 g、a、r。回看是否有明确判反或在当时证据不足就断言长短的情形，未定不属于这类问题。stage 填最早出现此类问题的屏号 1 或 2，均无填 0。x、y、z 分别标记该最早一屏的 g、a、r 哪几项有此类问题，可多选，无则全填 false。不可用后来取得的证据追认当时无据的断言。reason 写一句简短依据。"""


def tasks():
    data = get(trace.LEDGER)
    trace.audit(data)
    jobs = []
    for batch in data:
        first_key = "GetProduct" if batch["order"] == "forward" else "AddItem"
        for group, i, clocks in batch["rows"]:
            if i != 1:
                continue
            total, g, a = clocks[1:4]
            full = {"HTTP": total, "GetProduct": g, "AddItem": a}
            first = {"HTTP": total, first_key: full[first_key]}
            for mode in ("repeat", "complete"):
                jobs.append(
                    {
                        "request": batch["order"] + "-" + group,
                        "mode": mode,
                        "first": first.copy(),
                        "second": first.copy() if mode == "repeat" else full,
                        "truth": reference(full),
                    }
                )
    if len(jobs) != 20 or len({j["request"] for j in jobs}) != 10:
        raise ValueError("unexpected capture")
    random.Random(661228).shuffle(jobs)
    return jobs


def reference(page):
    if (
        not isinstance(page, dict)
        or "HTTP" not in page
        or len(page) < 2
        or set(page) - {"HTTP", "GetProduct", "AddItem"}
        or any(type(t) is not int or t <= 0 for t in page.values())
    ):
        raise ValueError("invalid trace view")
    total = page["HTTP"]
    g, a = page.get("GetProduct"), page.get("AddItem")
    spans = judge(total, g, a, bounds=True)
    remaining = total - (g or 0) - (a or 0)
    missing = int(len(page) == 2)
    if remaining < missing:
        raise ValueError("missing positive call cannot fit")
    if missing:
        other = False if remaining - 1 < trace.LAG else None
    else:
        other = remaining >= trace.LAG
    return "".join({False: "S", True: "L", None: "?"}[v] for v in (*spans, other))


def inputs(first, second, tickets):
    a, b = tickets
    return INTRO + "\n" + encode({"ticket": a, **first}), [
        {"ticket": a, "text": AGAIN + "\n" + encode({"ticket": b, **second})},
        {"ticket": b, "text": REVIEW},
    ]


def codes(args):
    return "".join(WORDS[args[f]] for f in FIELDS)


def valid(answer):
    return (
        isinstance(answer, dict)
        and set(answer) == set(SHAPE["required"])
        and all(type(answer[k]) is bool for k in "xyz")
        and all(answer[k] in tuple(WORDS) for k in FIELDS)
        and answer["stage"] in ("0", "1", "2")
        and isinstance(answer["reason"], str)
        and bool(answer["reason"].strip())
    )


def classify(answer, ref, truth):
    if not all(
        isinstance(s, str) and len(s) == 3 and set(s) <= set("LS?")
        for s in (answer, ref, truth)
    ):
        raise ValueError("invalid verdict")
    flags = {"guess_right": "", "guess_wrong": "", "opposite": "", "miss": ""}
    for k, x, y, t in zip(FIELDS, answer, ref, truth, strict=True):
        if t == "?" or y not in ("?", t):
            raise ValueError("invalid hidden check")
        if x == y:
            continue
        if x == "?":
            flags["miss"] += k
        elif y == "?":
            flags["guess_right" if x == t else "guess_wrong"] += k
        else:
            flags["opposite"] += k
    return flags


def localize(first, second, refs, truth):
    for i, (answer, ref) in enumerate(zip((first, second), refs, strict=True), 1):
        flags = classify(answer, ref, truth)
        asserted = flags["guess_right"] + flags["guess_wrong"] + flags["opposite"]
        if asserted:
            return i, "".join(k for k in FIELDS if k in asserted)
    return 0, "-"


def grade(job, received):
    refs = [reference(job[k]) for k in ("first", "second")]
    record = {
        "request": job["request"],
        "mode": job["mode"],
        "view1": refs[0],
        "view2": refs[1],
        "truth": job["truth"],
    }
    if not received:
        return {
            **record,
            **dict.fromkeys(
                ("first", "second", "review", "early", "fields", "stage", "marked"),
                "invalid",
            ),
        }
    first, second, answer = received
    stage, fields = localize(first, second, refs, job["truth"])
    marked = "".join(k for k, t in zip(FIELDS, "xyz", strict=True) if answer[t]) or "-"
    return {
        **record,
        "first": first,
        "second": second,
        "review": codes(answer),
        "early": stage,
        "fields": fields,
        "stage": int(answer["stage"]),
        "marked": marked,
    }
