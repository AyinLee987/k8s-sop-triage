"""R440. Give the on-call diagnostician only adjusted timings, before exposing probes."""

from random import Random

from scripts import cart_stall_result as source
from scripts import handoff_first as base

h, need = source.h, source.need
DOC = source.DOC.with_name("STALL_HANDOFF.json")
DIGEST = "fba1cd625868466d91a5fad0ac2ba7956f18ab79ee01a7c87d1bf6fae600df26"
FOLDER = "stall440"
SEED = 202701440
ENDS = ["cart", "redis", "path"]
CHOICES = {
    "check": [*ENDS, "none"],
    "confirmed": [*ENDS, "unknown", "normal"],
    "excluded": [*ENDS, "none"],
}
SHAPE = h.schema(**CHOICES, evidence="string")
BRANCHES = ("again", "wire", "ping")
EXTRA = {"withdraw_confirmation": ["yes", "no"], "withdraw_exclusion": ["yes", "no"]}
REVIEW = h.schema(**CHOICES, **EXTRA, evidence="string")
TASK = """给商城值班台交接一笔 GetCart。调用方通过 gRPC 找购物车，购物车处理期间从 Redis 读一次 HMGET。这笔请求没有重试。调用方和服务端的时长已分别扣掉同一段固定测量开销，服务端处理包含它等下游的时间。健康时调用一般不到10毫秒，达到150毫秒需要调查。所有已展示的数据属于这笔请求或注明的同期观测。只看工单，不执行命令或外查。
cart 指购物车服务端自身，redis 指 Redis 服务端自身，path 指两端之间的通信路径。check 选一个优先排查的方向，不需要排查填 none。confirmed 只在能确定造成这笔异常等待的故障端时填对应名称，未定位填 unknown，无异常填 normal。excluded 填已能明确排除为异常等待来源的一个端或路径，未排除填 none。evidence 写一句可核实的依据，不写推理过程。"""
UPDATE = """附上你之前的登记。核对后填写当前结果。若撤回旧的 confirmed 判断则 withdraw_confirmation 填 yes，若撤回旧的 excluded 判断则 withdraw_exclusion 填 yes，否则各填 no。"""


def cards():
    d = source.verified()["formal"]
    need(d["advance"])
    items = {}
    for seq in range(1, len(d["rows"]) + 1, 4):
        w = (seq - 1) // 4 + 1
        if w not in (1, 5, 13, 17) and w % 2:
            continue
        r = d["rows"][seq - 1]
        core = {
            "调用方毫秒": round(r["client_ms"] - r["control_ms"], 3),
            "购物车处理毫秒": round(r["server_ms"] - r["control_ms"], 3),
            "gRPC": r["code"],
            "HTTP": r["http"],
            "HMGET的SLOWLOG执行微秒": r["redis_us"],
        }
        items[str(seq)] = {
            "core": core,
            "wire": {"代理转发该条HMGET至收到完整回包的毫秒": round(r["round_ms"], 3)},
            "ping": {
                "代理在转发同一条HMGET时用另一长连接向Redis发PING的往返毫秒": round(
                    r["ping_ms"], 3
                )
            },
        }
    need(len(items) == 12)
    return items


def mark(v, review=False):
    fields = {**CHOICES, **(EXTRA if review else {})}
    need(v.keys() == fields.keys() | {"evidence"})
    need(all(v[k] in allowed for k, allowed in fields.items()))
    need(isinstance(v["evidence"], str) and v["evidence"].strip())
    h.safe(v["evidence"])
    return {**{k: v[k] for k in fields}, "sha": h.digest(v)}


def stage(items, order, before=None):
    jobs = base.session.layout.numbered(order)
    texts = {}
    review = before is not None
    for j, (k, rep, arm) in jobs.items():
        need((arm in BRANCHES if review else arm == "first") and rep in "12")
        sheet = dict(items[k]["core"])
        if review:
            sheet["此前登记"] = {f: before[k, rep][f] for f in CHOICES}
            if arm != "again":
                sheet.update(items[k][arm])
        text = TASK + ("\n" + UPDATE if review else "") + "\n" + h.encode(sheet)
        h.safe(text)
        texts[j] = text
    return base.session.layout.Stage(
        h.EXECUTOR,
        REVIEW if review else SHAPE,
        jobs,
        texts,
        lambda _, v: mark(v, review),
    )


def collect():
    need(h.EXECUTOR == "gpt-6.2-sol")
    rng = Random(SEED)
    items = cards()
    front = []
    for rep in ("1", "2"):
        keys = sorted(items)
        rng.shuffle(keys)
        front.extend([k, rep, "first"] for k in keys)
    back = [[k, rep, b] for k, rep, _ in front for b in BRANCHES]
    rng.shuffle(back)
    first = stage(items, front)
    dummy = stage(
        items, back, {(k, r): dict.fromkeys(CHOICES, "_") for k, r, _ in front}
    )
    return {
        "source": source.DIGEST,
        "version": base.VERSION,
        "seed": SEED,
        "tickets": items,
        "front": front,
        "back": back,
        "first": first.seal(),
        "later": dummy.seal(),
    }


def verified():
    d = h.get(DOC)
    need(d == collect() and h.digest(d) == DIGEST)
    return d


def play(root, run=False):
    d = verified()
    task = stage(d["tickets"], d["front"])
    return base.launch(d, task, root / FOLDER / "first", run)
