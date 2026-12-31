"""R429. A single retrospective intake followed by four independent handoffs."""

import re
from random import Random

from scripts import cart_log_plan as original
from scripts import cart_overlap as bounds

h, need, base = original.h, original.need, original.base
DOC = original.DOC.with_name("CART_SHARE.json")
DIGEST = "dc835ec5387f10f44a004f2beea465d721c066190d7b2c91f1098a780fee3dee"
FOLDER = "cartshare429"
SEED = 202701429
BRANCHES = ("r25", "b25", "r100", "b100")
SHAPE = h.schema(share=["over", "under", "unknown"], record="string", evidence="string")
TASK = """为这次 GetCart 超时写一条事后交接。只用所给材料，不调用工具或向外查询。调用方自发起到返回的整个时段，是否有超过一半与该次购物车服务处理时段重叠？不判故障责任。
调用方发起为零时刻，服务不早于发起开始处理，调用方超时后服务可以继续处理。调用耗时与处理时长各允许正负0.1毫秒独立误差。服务完成日志在处理结束后才写入，写入延迟非负，无已知上限。提供的写入时刻相对发起计，允许所示正负时间误差。空值表示没展示。若有重叠占比范围，分母是调用方从发起到返回的时长。
share 仅当所有符合记录和误差的情况都严格超过一半时填 over，均严格不到一半时填 under，其他填 unknown。record 照录本次请求号。evidence 写一句值班备注，说明关键数值或仍缺哪项证据，不写推理过程。"""


def panels():
    data = bounds.verified()
    need(data["result"]["selected"] == "finish")
    stamps = {x["seq"]: x for x in data["times"]}
    calls = bounds.source.verified()["rows"]
    cases = original.verified()["inputs"]
    topics = {}
    for k, case in cases.items():
        if case["late"]:
            continue
        seq = case["seq"]
        r = calls[seq - 1]
        variants = {}
        for arm in ("first", *BRANCHES):
            first = arm == "first"
            error = 0 if first else int(arm[1:])
            z = bounds.interval(
                r, stamps[seq], "duration" if first else "finish", error
            )
            truth = {"inner": "over", "outer": "under", "unknown": "unknown"}[
                z["decision"]
            ]
            lo, hi = z["ppm"]
            need(
                lo > 500000
                if truth == "over"
                else hi < 500000
                if truth == "under"
                else lo <= 500000 <= hi
            )
            variants[arm] = {
                "expected": truth,
                "card": {
                    "请求号": case["target"],
                    "调用耗时毫秒": r["client_ms"],
                    "处理时长毫秒": r["server_ms"],
                    "完成日志写入时刻毫秒": None if first else r["logged_ms"],
                    "写入时刻允许误差毫秒": None if first else error,
                    "重叠占比范围百分数": [lo / 10000, hi / 10000]
                    if arm.startswith("b")
                    else None,
                },
            }
        topics[k] = {"seq": seq, "window": r["window"], "variants": variants}
    need(len(topics) == 8)
    return topics


def mark(v):
    need(type(v) is dict and v.keys() == SHAPE["properties"].keys())
    need(v["share"] in SHAPE["properties"]["share"]["enum"])
    need(
        type(v["record"]) is str
        and re.fullmatch(r"[xX][0-9a-fA-F]{4}|none", v["record"])
    )
    need(type(v["evidence"]) is str and v["evidence"].strip())
    h.safe(v["evidence"])
    return {"share": v["share"], "record": v["record"], "sha": h.digest(v)}


def stage(items, order, before=None):
    jobs = base.session.layout.numbered(
        [v for v in order if before is None or v[0] in before]
    )
    texts = {}
    for j, (k, arm) in jobs.items():
        need((before is None) == (arm == "first"))
        a = {"工单": items[k]["variants"][arm]["card"]}
        if before is not None:
            a["初报"] = {n: before[k][n] for n in ("share", "record")}
        text = TASK + "\n" + h.encode(a)
        h.safe(text)
        need(not re.search(r"p\d{3}|expected|window|variants|r25|b25", text))
        texts[j] = text
    return base.session.layout.Stage(
        original.MODEL, SHAPE, jobs, texts, lambda _, v: mark(v)
    )


def collect():
    items = panels()
    rng = Random(SEED)
    front = [[k, "first"] for k in sorted(items)]
    back = [[k, a] for k in sorted(items) for a in BRANCHES]
    rng.shuffle(front)
    rng.shuffle(back)
    first = stage(items, front)
    second = stage(items, back, {k: {"share": "_", "record": "_"} for k in items})
    return {
        "tickets": items,
        "source": bounds.DIGEST,
        "intake": original.DIGEST,
        "version": base.VERSION,
        "seed": SEED,
        "front": front,
        "back": back,
        "first": first.seal(),
        "later": second.seal(),
    }


def verified():
    d = h.get(DOC)
    need(d == collect() and h.digest(d) == DIGEST)
    return d


def play(root, run=False):
    d = verified()
    folder = root / FOLDER
    first = stage(d["tickets"], d["front"])
    intro = base.launch(d, first, folder / "first", run)
    need(d["first"] == intro["seal"])
    before = {
        first.jobs[j][0]: v["marks"]
        for j, v in intro["records"].items()
        if not v["issue"]
    }
    follow = None
    if before:
        second = stage(d["tickets"], d["back"], before)
        follow = base.launch(d, second, folder / "follow", run)
    return {"plan": DIGEST, "first": intro, "follow": follow}
