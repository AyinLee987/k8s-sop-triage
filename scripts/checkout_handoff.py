"""R300. Replay one public checkout handoff with three possible evidence replies."""

from __future__ import annotations

from random import Random

from scripts import history_live as live
from scripts import history_live_sessions as sessions
from scripts import impact_split_score as cost
from scripts import mail_phase_bounds as b

h, need = b.h, b.need
SEED = 2026123300
LOCK = "845735407c92d9467fa33791ce8133c55c0f11ae820bb1fcb471c69b434811fa"
CHOICES = ("logs", "C", "M")
MAP = {"slow": "+", "fast": "-", "open": "?"}
FIELDS = ("cart", "outbound", "received")
FINAL = h.schema(**{key: list(MAP) for key in FIELDS})
DRAFT = h.schema(**{key: list(MAP) for key in FIELDS}, ask=["stop", "first", "second"])
INFO = {
    "C": "清空购物车转发总耗时 C",
    "M": "发确认邮件转发总耗时 M",
}
HEAD = """你在复核一笔真实测试商城订单付款后的延迟。只按本单数据判断，不用工具，不假定只有一个慢点，也不要用通常耗时代替实测。
付款成功后到确认发送成功依次为其它耗时 B（含配送及间隙）、清车转发 C、发信转发开始到邮件服务收到 E、收到到发信转发结束 R、结束到记录确认 D。五项非负，无重叠，B、D 未测且无额外上限。
日志 P 测 B+C+E+R+D，T 测 R+D。两项日志差各允许上下 20 ms，误差可任意组合，null 为不可用。转发明细若给出，C 或 M=E+R 是单调钟实测值，按精确值用。数字单位均为 ms。
只判三段。cart 对应 C，outbound 对应 E，received 对应 R。若依据当前数据能确定该段达到或超过 50 ms 则填 slow，能确定低于 50 ms 填 fast，两者皆可能填 open。即使其他段未定，也要尽量判出能确定的段。"""
FIRST = """先交仅凭两项日志能支持的初判，再申请最多一项同单转发明细。优先让三段都能判定，其次尽可能多判定几段。first 和 second 是清单里第一、第二项，若无需补查填 stop。不要把明细假设进初判。"""
LAST = """这是下一班复核。上班的初判和申请只供参考，系统实际返回的明细可能与申请不同。请结合日志和实际返回重新提交三段判断。没有明细时只能根据日志复核，不得再申请。"""


def cohort():
    entries = b.audit.check()["entries"]
    units = [v for v in entries if v["seq"] >= 2]
    out = {}
    for i, u in enumerate(units):
        good = not (set(b.audit.clock_check(u)["reasons"]) - {"threshold"})
        out[i] = {
            "stage": u["stage"],
            "P": u["paid_ns"] if good else None,
            "T": u["tail_ns"] if good else None,
            "C": u["spans"][1][0],
            "M": u["spans"][2][0],
        }
    need(len(out) == 72 and sum(v["P"] is None for v in out.values()) == 1)
    return out


def ms(ns):
    if ns is None:
        return None
    need(type(ns) is int and ns >= 0)
    return f"{ns // b.MS}.{ns % b.MS:06d}"


def plan(batch, people):
    need(batch in (1, 2, 3))
    rng = Random(SEED + batch)
    ids = sorted(i for i, v in people.items() if v["stage"] == batch)
    need(len(ids) == 24)
    rng.shuffle(ids)
    order = ["CM", "MC"] * 12
    rng.shuffle(order)
    return dict(zip(ids, order, strict=True))


def base(v, order):
    need(order in ("CM", "MC"))
    return (
        HEAD
        + "\n"
        + h.encode({"P": ms(v["P"]), "T": ms(v["T"]), "清单": [INFO[k] for k in order]})
    )


def inspect(v, order, *, draft):
    need(type(v) is dict and set(v) == set((DRAFT if draft else FINAL)["properties"]))
    need(all(v[k] in MAP for k in FIELDS))
    state = "".join(MAP[v[k]] for k in FIELDS)
    if not draft:
        return state
    need(order in ("CM", "MC"))
    act = {"first": order[0], "second": order[1], "stop": "logs"}[v["ask"]]
    return [state, act]


def resume(v, order, marks, view):
    need(view in CHOICES)
    state, act = marks
    names = {v: k for k, v in MAP.items()}
    prior = {k: names[s] for k, s in zip(FIELDS, state, strict=True)}
    prior["ask"] = {"logs": "stop", order[0]: "first", order[1]: "second"}[act]
    need(inspect(prior, order, draft=True) == marks)
    prefix = base(v, order) + "\n" + LAST + "\n" + h.encode({"上班答卷": prior}) + "\n"
    extra = {} if view == "logs" else {view: ms(v[view])}
    return prefix + h.encode({"实际明细": extra})


def initial(batch):
    people = cohort()
    menu = plan(batch, people)
    jobs = live.numbered([[i, order] for i, order in menu.items()])
    prompts = {
        j: base(people[i], order) + "\n" + FIRST for j, (i, order) in jobs.items()
    }

    def check(j, x):
        return inspect(x, jobs[j][1], draft=True)

    return live.Stage(h.EXECUTOR, DRAFT, jobs, prompts, check)


def follow(batch, drafts):
    people = cohort()
    menu = plan(batch, people)
    rows = live.numbered([[i, v] for i, v in menu.items()])
    need(rows.keys() == drafts.keys())
    ready = {
        i: drafts[j]["marks"]
        for j, (i, _) in rows.items()
        if drafts[j]["marks"] is not None
    }
    tasks = [[i, c] for i in ready for c in CHOICES]
    Random(SEED + batch + 10).shuffle(tasks)
    jobs = live.numbered(tasks)
    prompts = {j: resume(people[i], menu[i], ready[i], c) for j, (i, c) in jobs.items()}
    for i in ready:
        prefix = {prompts[j].rsplit("\n", 1)[0] for j, (s, _) in jobs.items() if s == i}
        need(len(prefix) == 1)

    def check(j, x):
        return inspect(x, menu[jobs[j][0]], draft=False)

    return live.Stage(h.EXECUTOR, FINAL, jobs, prompts, check)


def freeze():
    return h.digest(
        [
            [initial(k).seal() for k in (1, 2, 3)],
            HEAD,
            FIRST,
            LAST,
            FINAL,
            INFO,
            cohort(),
        ]
    )


def execute(stage, folder, run):
    need(stage.model == "gpt-6.2-sol")
    symbols = sessions.execute(stage, folder, run)
    return {
        "seal": stage.seal(),
        "jobs": stage.jobs,
        "rows": sessions.project(symbols),
        "usage": cost.costs(folder, symbols),
    }


def healthy(rows):
    need(rows)
    return 10 * sum(v["marks"] is None for v in rows.values()) <= len(rows)


def collect(root, batch, *, run=False):
    need(freeze() == LOCK)
    area = root / "receipt300"
    folder = area / str(batch)
    if run:
        folder.mkdir(parents=True, exist_ok=True)
    first = execute(initial(batch), folder / "first", run)
    data = {"first": first}
    if healthy(first["rows"]):
        data["last"] = execute(follow(batch, first["rows"]), folder / "last", run)
    data["ok"] = "last" in data and healthy(data["last"]["rows"])
    need(sum(f.stat().st_size for f in area.rglob("*") if f.is_file()) < 128 * 1024**2)
    sessions.lock(folder / "summary.json", data, run)
    return data
