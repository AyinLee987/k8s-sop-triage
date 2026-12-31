"""R426. Only reveal the GetCart records available at handoff time."""

import re
from random import Random

from scripts import cart_frame_result as source
from scripts import handoff_first as base

h, need = base.h, base.need
DOC = source.DOC.with_name("CART_LOG_PLAN.json")
DIGEST = "44e1d7fc457d5806780820516e8eb3039bf0b1b3c9802f1f2061a9c6cf628a0b"
SEED = 202701426
FOLDER = "cartlog426"
ARMS = ("all", "same")
MODEL = "gpt-6.2-sol"
FIELDS = ("priority", "located", "redis", "record")
SHAPE = h.schema(
    priority=["outer", "inner"],
    located=["outer", "inner", "unknown"],
    redis=["yes", "no"],
    record="string",
    evidence="string",
)

TASK = """你负责一次在线商城 GetCart 的超时交接。调用方通过 gRPC 请求购物车，购物车在处理期间会读 Redis。下方是调用方和购物车两处的观测。查询结果按写入先后排列，接口相同，查询不保证收齐。请求号可跨两处比对。处理毫秒是购物车处理这次请求的时长，状态来自 HTTP 完成日志。仅用此刻工单，不能执行命令或向外查询。
priority 必须选一段优先排查。outer 代表购物车处理时间之外的等待，inner 代表购物车处理期间的等待。located 记录从现有证据已能定位的主要等待范围，无法定位填 unknown。redis 用 yes 或 no 表示能否确认 Redis 命令本身执行慢。record 填本次采用的那一条完成日志的请求号，未采用填 none。evidence 写一句值班备注，说明可核对的事实和局限，不写推理过程。"""


def aliases(seq):
    return [f"x{n:04X}" for n in Random(SEED + seq).sample(range(65536), 8)]


def cases():
    data = source.verified()
    need(data["result"]["advance"] and data["result"]["old_passed"] is False)
    result = {}
    for win in (2, 4, 5, 7):
        timed = [
            r
            for r in data["rows"]
            if r["window"] == win and r["code"] == source.previous.TIMEOUT
        ]
        need(len(timed) == 8)
        for r in timed[:2]:
            seq = r["seq"]
            need(r["logged_ms"] <= 500 and seq >= 8)
            expected = {"A": "outer", "B": "inner"}[r["arm"]]
            for late in [False, True] if expected == "outer" else [False]:
                key = f"p{seq:03}" + ("d" if late else "")
                result[key] = {
                    "seq": seq,
                    "window": win,
                    "late": late,
                    "target": aliases(seq)[-1],
                    "expected": expected,
                    "visible": [not late and r["logged_ms"] <= r["client_ms"], True],
                }
    need(len(result) == 12)
    return result


def cards(inputs):
    items = source.verified()["rows"]
    pages = {}
    for k, v in inputs.items():
        seq = v["seq"]
        group = items[seq - 8 : seq]
        target = group[-1]
        keys = aliases(seq)
        need(keys[-1] == v["target"] and target["seq"] == seq)
        lines = [
            {"请求号": key, "HTTP": r["http"], "处理毫秒": r["server_ms"]}
            for key, r in zip(keys, group, strict=True)
        ]
        for arm in ARMS:
            for stage, available in enumerate(v["visible"]):
                chosen = lines[:-1] if arm == "all" else []
                if available:
                    chosen = chosen + [lines[-1]]
                pages[k, arm, stage] = {
                    "截点": ["调用者返回时", "自发起经过500毫秒"][stage],
                    "调用记录": {
                        "请求号": keys[-1],
                        "结果": target["code"],
                        "耗时毫秒": target["client_ms"],
                        "期限毫秒": target["limit_ms"],
                    },
                    "购物车完成日志": chosen,
                }
    return pages


def mark(v):
    need(type(v) is dict and v.keys() == SHAPE["properties"].keys())
    for field, spec in SHAPE["properties"].items():
        need(type(v[field]) is str and v[field].strip())
        if "enum" in spec:
            need(v[field] in spec["enum"])
    need(re.fullmatch(r"[xX][0-9a-fA-F]{4}|none", v["record"]))
    h.safe(v["evidence"])
    return {**{name: v[name] for name in FIELDS}, "sha": h.digest(v)}


def prompt(card, before):
    note = {}
    if before is not None:
        note["初报"] = {name: before[name] for name in FIELDS}
    text = TASK + "\n" + h.encode({**card, **note})
    h.safe(text)
    need(not re.search(r"p\d{3}|\barm\b|expected|visible|注入|优先级答案", text))
    return text


def stage(inputs, joblist, which, prior=None):
    pages = cards(inputs)
    need(h.EXECUTOR == MODEL)
    jobs = base.session.layout.numbered(
        [key for key in joblist if not which or tuple(key) in prior]
    )
    texts = {
        j: prompt(pages[k, a, which], prior[k, a] if which else None)
        for j, (k, a) in jobs.items()
    }
    return base.session.layout.Stage(MODEL, SHAPE, jobs, texts, lambda _, v: mark(v))


def collect():
    inputs = cases()
    rng = Random(SEED)
    order = []
    for _ in range(2):
        pairs = [[k, a] for k in sorted(inputs) for a in ARMS]
        rng.shuffle(pairs)
        order.append(pairs)
    first = stage(inputs, order[0], 0)
    blank = {tuple(key): dict.fromkeys(FIELDS, "_") for key in order[0]}
    second = stage(inputs, order[1], 1, blank)
    return {
        "source": source.DIGEST,
        "version": base.VERSION,
        "seed": SEED,
        "inputs": inputs,
        "order": order,
        "first": first.seal(),
        "follow_template": second.seal(),
    }


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and d == collect())
    return d


def play(root, run=False):
    d = verified()
    folder = root / FOLDER
    first = stage(d["inputs"], d["order"][0], 0)
    front = base.launch(d, first, folder / "first", run)
    need(front["seal"] == d["first"])
    previous = {
        tuple(first.jobs[k]): v["marks"]
        for k, v in front["records"].items()
        if not v["issue"]
    }
    back = None
    if previous:
        later = stage(d["inputs"], d["order"][1], 1, previous)
        back = base.launch(d, later, folder / "second", run)
    return {"plan": DIGEST, "first": front, "second": back}
