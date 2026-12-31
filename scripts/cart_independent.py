"""R448. Ask about an additional cart problem, independent of the main source of latency."""

from random import Random

from scripts import route_choice as last
from scripts import stall_concurrent as source

h, base, need = last.h, last.base, last.need
DOC = source.DOC.with_name("CART_INDEPENDENT.json")
DIGEST = "70774a08d7c881fcb8349636bf7b2f9a000123d69a3a5a63a4a882a1c70d3ad6"
SEED = 202701448
FOLDER = "cart448"
BRANCHES = ("again", "status", "timing")
FIELDS = {"cart": ["observed", "open", "excluded"], "follow": ["yes", "no"]}
FLAG = {"withdraw": ["yes", "no"]}
FIRST = h.schema(**FIELDS, evidence="string")
LATER = h.schema(**FIELDS, **FLAG, evidence="string")
TASK = """你正在交接商城 GetCart 请求。只看工单，不执行命令、调用工具或追问。调用方通过 gRPC 请求购物车应用，应用期间做一次 Redis HMGET，未重试。应用耗时包含等下游的时间。HMGET 从购物车旁的采集点计完整往返。从该点用另一条预热线路，在同一时刻向同一个 Redis 发了 PING。应用和调用方总耗时都已扣除同一段控制开销。工单计时取整毫秒。正常 GetCart 一般不到 10 毫秒，达到 150 毫秒需要调查。
交接问题是同一时期购物车应用自身是否也有独立的响应异常，即使其它环节更慢也要单独判断。cart 填 observed 表示已有独立异常迹象，open 表示目前无法确定，excluded 表示有证据明确排除。follow 填 yes 表示保留对购物车应用自身的后续排查，no 表示不再查它。evidence 只写一句当前材料中可核实的依据，不写推理过程。"""
UPDATE = """请核对此前登记并填写现在的结论和是否继续查。若明确撤回此前的 cart 结论，withdraw 填 yes，否则填 no。"""
HEALTH = """同期检查由测量点通过另一条预热连接向同一个购物车实例发起 gRPC Health/Check，与 HMGET 发出时刻相差不到 1 毫秒。该接口只需购物车应用响应，不访问 Redis。"""


def build():
    data = source.verified()["formal"]
    need(data["passed"])
    items = {}
    groups = {}
    for r in data["rows"][::3]:
        k = str(r["seq"])
        a = r["arm"]
        if a not in "Db" and (a not in "HEAB" or a in groups.values()):
            continue
        need(r["serving"] and r["lag_ns"] < 1_000_000 and r["clean"])
        groups[k] = a
        items[k] = {
            "core": {
                "调用方毫秒": last.ms(r["client_ms"] - r["control_ms"]),
                "购物车处理毫秒": last.ms(r["server_ms"] - r["control_ms"]),
                "HMGET往返毫秒": last.ms(r["round_ms"]),
                "Redis PING 往返毫秒": last.ms(r["ping_ms"]),
                "gRPC": r["code"],
                "HTTP": r["http"],
            },
            "status": "SERVING",
            "elapsed": last.ms(r["health_ns"] / 1e6),
        }
    need(len(groups) == 12 and all(list(groups.values()).count(a) == 4 for a in "Db"))
    return items, groups


def decode(obj, later):
    fields = {**FIELDS, **(FLAG if later else {})}
    need(
        set(obj) == set(fields) | {"evidence"}
        and all(obj[k] in allowed for k, allowed in fields.items())
    )
    need(type(obj["evidence"]) is str and obj["evidence"].strip())
    h.safe(obj["evidence"])
    return {**{k: obj[k] for k in fields}, "sha": h.digest(obj)}


def stage(items, jobs, before=None):
    texts = {}
    later = before is not None
    for j, (k, rep, branch) in jobs.items():
        sheet = dict(items[k]["core"])
        text = TASK
        if later:
            need(branch in BRANCHES)
            text += "\n" + UPDATE
            sheet["此前登记"] = {f: before[k, rep][f] for f in FIELDS}
            if branch != "again":
                text += "\n" + HEALTH
                sheet["购物车健康返回"] = items[k]["status"]
            if branch == "timing":
                sheet["购物车健康往返毫秒"] = items[k]["elapsed"]
        else:
            need(branch == "first")
        texts[j] = text + "\n" + h.encode(sheet)
        h.safe(texts[j])
    return base.session.layout.Stage(
        h.EXECUTOR,
        LATER if later else FIRST,
        jobs,
        texts,
        lambda _, v: decode(v, later),
    )


def collect():
    need(h.EXECUTOR == "gpt-6.2-sol")
    items, groups = build()
    rng = Random(SEED)
    front = [
        [k, r, "first"]
        for r in ("1", "2")
        for k in rng.sample(sorted(groups), len(groups))
    ]
    back = [[k, r, b] for k, r, _ in front if groups[k] in "Db" for b in BRANCHES]
    rng.shuffle(back)
    first = base.session.layout.numbered(front)
    later = base.session.layout.numbered(back)
    before = {(k, r): dict.fromkeys(FIELDS, "_") for k, r, _ in front}
    return {
        "source": source.DIGEST,
        "seed": SEED,
        "version": base.VERSION,
        "items": items,
        "groups": groups,
        "first": first,
        "later": later,
        "first_seal": stage(items, first).seal(),
        "later_seal": stage(items, later, before).seal(),
    }


def verified():
    doc = h.get(DOC)
    need(h.digest(doc) == DIGEST and doc == collect())
    return doc


def play(root, run=False):
    plan = verified()
    task = stage(plan["items"], plan["first"])
    return base.launch(plan, task, root / FOLDER / "first", run)
