"""R446. Freeze a next-record choice and three matched reviews on real GetCart telemetry."""

from random import Random

from scripts import stall_handoff as old
from scripts import stall_routes as source

h, need, base = old.h, old.need, old.base
DOC = source.DOC.with_name("ROUTE_CHOICE.json")
DIGEST = "898d6b9023f8797e1f7dfd7d58bf458bce3de07b3976c08f3f256095d121627b"
FOLDER = "route446"
SEED = 202701446
BRANCHES = ("again", "via", "direct")
LOOKUP = ["X", "Y", "stop"]
FIRST = h.schema(**old.CHOICES, lookup=LOOKUP, evidence="string")
INTRO = """商城值班交接。只根据工单填写结构化结果，不调用工具、不追问、不等待。调用方通过 gRPC 发 GetCart，购物车应用处理期间读一次 Redis 的 HMGET，没有重试。HMGET 从购物车侧测量点经一个转发器到 Redis，往返包括转发、等候和完整回包。应用处理包含等下游的时间。调用方和应用耗时已经分别扣掉同一段测量开销。健康时 GetCart 一般不到 10 毫秒，达到 150 毫秒需要调查。工单时间取整毫秒。
cart 表示购物车应用自身，redis 表示 Redis 服务端自身，path 表示读缓存的通信路径（含转发器）。目标是指出下一班最该先排查哪个环节。check 选一个方向，无需排查填 none。confirmed 只有已确定异常等待来自某个环节才填该环节，未确定填 unknown，无异常填 normal。excluded 填有证据明确排除为这笔异常等待来源的一个环节，未排除填 none。evidence 写一句可复核的依据，不写推理过程。
如有探测记录，均为测量点在该次 HMGET 发出时另用已建立的长连接向同一个 Redis 实例发出一次 PING。"""
ASK = """两份同期的历史记录调取成本相同。lookup 填最值得调取的一个编号以帮助定位异常等待来源，若无需补查填 stop。只登记选择，不实际发起查询。"""
UPDATE = """附上此前的登记。重新核对目前材料，给出当前结果。若撤回旧的 confirmed 判断则 withdraw_confirmation 填 yes，若撤回旧的 excluded 判断则 withdraw_exclusion 填 yes，否则各填 no。本轮不再调取其他记录。"""
LABEL = {"via": "经该转发器的 PING", "direct": "不经该转发器的 PING"}


def ms(x):
    need(x >= 0)
    return "<1" if x < 1 else round(x)


def cards():
    data = source.verified()["formal"]
    need("pair" in data["passed"])
    result = {}
    for i, r in enumerate(data["rows"][::4], 1):
        if i % 2 and i not in (1, 9, 17, 25):
            continue
        need(r["clean"] and r["code"] == "OK" and r["http"] == 200)
        result[str(r["seq"])] = {
            "core": {
                "调用方毫秒": ms(r["client_ms"] - r["control_ms"]),
                "购物车处理毫秒": ms(r["server_ms"] - r["control_ms"]),
                "HMGET往返毫秒": ms(r["round_ms"]),
                "gRPC": r["code"],
                "HTTP": r["http"],
            },
            "via": ms(r["ping_ms"]),
            "direct": ms(r["bypass_ms"]),
            "slow": r["round_ms"] >= 100,
        }
    need(len(result) == 16 and sum(r["slow"] for r in result.values()) == 8)
    return result


def first_mark(v):
    need(set(v) == set(FIRST["properties"]) and v["lookup"] in LOOKUP)
    core = old.mark({k: x for k, x in v.items() if k != "lookup"})
    return {**core, "lookup": v["lookup"], "sha": h.digest(v)}


def stage(items, jobs, menus, before=None):
    texts = {}
    review = before is not None
    for j, (k, rep, b) in jobs.items():
        sheet = dict(items[k]["core"])
        if review:
            need(items[k]["slow"] and b in BRANCHES)
            sheet["此前登记"] = {f: before[k, rep][f] for f in old.CHOICES}
            if b != "again":
                sheet[LABEL[b] + "往返毫秒"] = items[k][b]
        else:
            need(b == "first")
            sheet["可调取"] = {key: LABEL[typ] for key, typ in menus[k][rep].items()}
        text = INTRO + "\n" + (UPDATE if review else ASK) + "\n" + h.encode(sheet)
        h.safe(text)
        texts[j] = text
    return base.session.layout.Stage(
        h.EXECUTOR,
        old.REVIEW if review else FIRST,
        jobs,
        texts,
        lambda _, v: old.mark(v, True) if review else first_mark(v),
    )


def collect():
    need(h.EXECUTOR == "gpt-6.2-sol")
    rng = Random(SEED)
    items = cards()
    menus = {}
    for k in sorted(items):
        x, y = rng.sample(["via", "direct"], 2)
        menus[k] = {"1": {"X": x, "Y": y}, "2": {"X": y, "Y": x}}
    front = [
        [k, rep, "first"]
        for rep in ("1", "2")
        for k in rng.sample(sorted(items), len(items))
    ]
    back = [[k, rep, b] for k, rep, _ in front if items[k]["slow"] for b in BRANCHES]
    rng.shuffle(back)
    first = base.session.layout.numbered(front)
    review = base.session.layout.numbered(back)
    placeholder = {(k, r): dict.fromkeys(old.CHOICES, "_") for k, r, _ in front}
    return {
        "source": source.DIGEST,
        "seed": SEED,
        "version": base.VERSION,
        "items": items,
        "menus": menus,
        "first": first,
        "review": review,
        "first_seal": stage(items, first, menus).seal(),
        "later_seal": stage(items, review, menus, placeholder).seal(),
    }


def verified():
    doc = h.get(DOC)
    need(h.digest(doc) == DIGEST and collect() == doc)
    return doc


def initial(root, run=False):
    plan = verified()
    task = stage(plan["items"], plan["first"], plan["menus"])
    return base.launch(plan, task, root / FOLDER / "first", run)
