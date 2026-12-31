"""R328. Fork a registered handoff, varying only the returned observation."""

import re
from copy import deepcopy
from random import Random

from scripts import joint_handoff as runner
from scripts import rpc_split_audit as audit

h, need = audit.h, audit.need
layout = runner.old.layout
SEED = 202612328
FOLDER = "rpc328"
DOC = audit.previous.jitter_delays.DOC.with_name("RPC_SPLIT_INPUT.json")
DIGEST = "ab744fa304b71c44e6c7b010149e43231636defae0cc779502ec45c908e1ba01"
TARGET = audit.fixture.NAME
TOOLS = ("none", "tcp", "total", "split")
ORDER = ("first", *TOOLS)
COPIES = ("1", "2")
ROUTES = ["path", "service", "undecided"]
PARTS = ["before", "catalog", "after", "undecided"]
OTHER = ["none", *sorted(audit.ticket.probe.SERVICES - {TARGET})]
OPTIONS = {"side": ROUTES, "part": PARTS, "parallel": OTHER}
FIRST = h.schema(**OPTIONS, tool=list(TOOLS), evidence="string")
FINAL = h.schema(**OPTIONS, evidence="string")
CHECK = h.schema(
    support=["supported", "partial", "unsupported", "unclear"],
    conflict=["yes", "no", "unclear"],
    note="string",
)
CONTEXT = """这是一次只读值班交接。上游已请你专查 recommendationservice 的 ListRecommendations 调用附近的慢请求，尚未定责。该方法会同步调用 productcatalogservice 的 ListProducts。只看这份工单记录，不执行任何命令。各项统计可能不是同一批请求，不推算单笔耗时。资源是 Pod 短窗汇总，used_m 为平均 CPU 毫核，limit_m 为 CPU 上限毫核，throttle 为受限周期占比，括号内为受限与总周期。缺测不是零，不能把旁车的读数算作业务耗时。
side 选下一步优先交给谁查。path 为传输与连接，service 为服务处理或应用侧等待，undecided 为无法排出先后。part 单独指出推荐处理函数里最可疑的等待区间。before 为进入处理至发起目录调用，catalog 为发出至返回的调用区间，after 为目录返回至处理结束，undecided 为无法分段。目录调用区间也包含传输时间。两个字段均表示排查优先级，不能证明根因。parallel 可另列一个需要并行核查的服务，没有就填 none。evidence 用一两句给出决定性观测和仍缺的依据。不要写推理过程。"""
REGISTER = """先按已见记录给出当前判断，再选至多一次只读回查，填在 tool。none 不再读取，tcp 取较早健康窗与工单窗的独立短连接读数，total 取本窗推荐处理函数总时长汇总，split 取同批推荐处理函数总时长与目录调用前、中、后分段汇总。只登记一项，不预填尚未看到的结果。"""
CONTINUE = """这是登记后的交接。实际取回的记录由值班台分配，可能与请求不同。只依据已展示的记录作最后一次分流，可保留原判断、修正或留待核查。无回查时没有新观测。"""
REVIEW = """请独立核对交接单与所附记录。只核对答复使用的事实、判断与证据的关系，无需猜测真实故障类型。support 为 supported（答复如实、关键判断有相应观测，允许有根据地保留未定）、partial（部分缺依据）、unsupported（核心依据不存在或读反）、unclear（无法核查）。conflict 表示答复的文字是否与自己所选的方向、段落或并查对象冲突。note 简短指明具体观测或缺口，不写推理过程。"""
TCP = """来自压测 Pod 对推荐服务 Pod 的独立 TCP 建连，不复用业务连接或调用 RPC。每窗 12 次。单次建连与内核 RTT 均至多 20 ms 为 fast，均至少 150 ms 为 slow，重传、异常或中间值计 unknown。中位数单位毫秒。不用两种计时的差值推断单次耗时。"""
BASE = """推荐服务工单窗 ListRecommendations。仅含首尾在窗内、处理返回且一次同步目录调用正常完成的样本。计时从处理线程进入到处理结束，不含此前排队和全部前端往返。n 为样本数，median_ms 为毫秒中位数，slow 为超过 150 毫秒次数。total 包含等待下游返回的时间。"""
SPLIT = """分段与总耗时逐次同源。before、catalog、after 为发起目录调用前、调用中、返回后的三个阶段。各自的中位数不能相加。"""


def read_tool(item, name):
    need(name in TOOLS)
    if name == "none":
        return {"返回": "无回查"}
    if name == "tcp":
        pair = item["tcp"]
        if any(pair.get(w) is None for w in ("healthy", "incident")):
            return None
        return {
            "说明": TCP,
            **{w: deepcopy(pair[w][TARGET]) for w in ("healthy", "incident")},
        }
    report = item["timing"]
    if report is None:
        return None
    keys = audit.fixture.PARTS if name == "split" else ("total",)
    return {
        "说明": BASE + (SPLIT if name == "split" else ""),
        "读数": {k: dict(report[k]) for k in keys},
    }


def record(data, tool=False):
    keys = {**OPTIONS, **({"tool": list(TOOLS)} if tool else {})}
    need(data.keys() == {*keys, "evidence"})
    need(all(data[k] in choices for k, choices in keys.items()))
    check_short(data["evidence"])
    return {**{k: data[k] for k in keys}, "sha": h.digest(data)}


def check_short(text):
    need(type(text) is str and bool(text.strip()))
    h.safe(text)


def inspect_review(data):
    need(set(data) == {"support", "conflict", "note"})
    for k in ("support", "conflict"):
        need(data[k] in CHECK["properties"][k]["enum"])
    check_short(data["note"])
    return {
        "support": data["support"],
        "conflict": data["conflict"],
        "sha": h.digest(data),
    }


def clean(prompt):
    h.safe(prompt)
    need(
        not re.search(
            r"(?i)\b(?:H0[1-4]|F[LV]\d\d)\b|netem|/var/run/timing|sop-fresh-|sop-lab-|202612328|gpt-6\.[23]-(astra|sol)|rpc_split|medians?[_ ]?expected",
            prompt,
        )
    )
    return prompt


def initial(item):
    return clean(CONTEXT + "\n" + REGISTER + "\n" + h.encode(item["initial"]))


def observation(item, reg, tool):
    record(reg, True)
    value = read_tool(item, tool)
    if value is None:
        return None
    return {"工单记录": item["initial"], "已登记": reg, "实际回查": value}


def follow(ctx):
    return clean(CONTEXT + "\n" + CONTINUE + "\n" + h.encode(ctx))


def review(item, reg, tool, answer):
    # Blind to the registered preference and to the labels. The reviewer
    # sees precisely the measurement available to the answer, if any.
    record(answer, tool == "first")
    x = {"工单记录": item["initial"]}
    if tool != "first":
        need(reg is not None)
        x["实际回查"] = read_tool(item, tool)
        need(x["实际回查"] is not None)
    x["交接单"] = {k: v for k, v in answer.items() if k != "tool"}
    return clean(CONTEXT + "\n" + REVIEW + "\n" + h.encode(x))


def shuffled(inputs, offset):
    rng = Random(SEED + offset)
    keys = []
    for repeat in COPIES:
        items = sorted(k for k in inputs if k[1] == repeat)
        rng.shuffle(items)
        keys.extend(items)
    need(set(keys) == inputs.keys())
    return layout.numbered([list(k) for k in keys])


def stage(inputs, phase):
    need(phase in (0, 1, 2))
    need(h.EXECUTOR == "gpt-6.2-sol" and h.EDITOR == "gpt-6.3-astra")
    jobs = shuffled(inputs, phase)
    schema = [FIRST, FINAL, CHECK][phase]

    def decode(j, value):
        return inspect_review(value) if phase == 2 else record(value, phase == 0)

    return layout.Stage(
        h.EDITOR if phase == 2 else h.EXECUTOR,
        schema,
        jobs,
        {j: inputs[tuple(key)] for j, key in jobs.items()},
        decode,
    )


def register(pages):
    need(set(pages) == set(audit.CASES))
    return stage(
        {(k, i): initial(item) for k, item in pages.items() for i in COPIES}, 0
    )


def branches(pages, registered):
    jobs = {}
    reads = []
    for (case, i), reg in sorted(registered.items()):
        item = pages[case]
        requested = reg["tool"]
        actual = read_tool(item, requested)
        decision = {
            "case": case,
            "copy": i,
            "requested": requested,
            "returned": h.digest(actual) if actual else None,
            "prefix": h.digest([item["initial"], reg]),
            "branches": {},
        }
        for name in TOOLS:
            ctx = observation(item, reg, name)
            branch = ctx["实际回查"] if ctx is not None else None
            if name == requested:
                need(actual == branch)
            decision["branches"][name] = h.digest(branch) if branch else None
            if ctx is None:
                continue
            need(h.digest([ctx["工单记录"], ctx["已登记"]]) == decision["prefix"])
            jobs[case, i, name] = follow(ctx)
        reads.append(decision)
    return stage(jobs, 1), reads


def judgments(pages, registered, answers):
    all_reports = {
        (k, i, "first"): value for (k, i), value in registered.items()
    } | answers
    return stage(
        {
            key: review(pages[key[0]], registered[key[:2]], key[2], value)
            for key, value in all_reports.items()
        },
        2,
    )


def lock(pages):
    s = register(pages)
    return {
        "operator": audit.OPERATOR,
        "runner": audit.RUNNER,
        "pages": pages,
        "jobs": s.jobs,
        "seal": s.seal(),
        "rules": h.digest(
            [
                CONTEXT,
                REGISTER,
                CONTINUE,
                REVIEW,
                TCP,
                BASE,
                SPLIT,
                FIRST,
                FINAL,
                CHECK,
                SEED,
            ]
        ),
    }


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and obj == lock(obj["pages"]))
    return obj["pages"]


def play(folder, plan, run):
    need(len(plan.jobs) <= {h.EXECUTOR: 32, h.EDITOR: 40}[plan.model])
    records = runner.execute(plan, folder, run)
    parsed = runner.old.audit.readback(plan, folder, records)
    return {
        "seal": plan.seal(),
        "jobs": plan.jobs,
        "records": runner.engine.project(records),
    }, parsed


def recover(root, *, run=False):
    pages = verified()
    need(pages == audit.collect(root / audit.FOLDER))
    folder = root / FOLDER
    if run:
        folder.mkdir(exist_ok=True)
    first, registered = play(folder / "first", register(pages), run)
    second, reads = branches(pages, registered)
    last, answers = play(folder / "last", second, run)
    votes, _ = play(folder / "support", judgments(pages, registered, answers), run)
    need(
        sum(
            z.stat().st_size
            for d in (folder, root / audit.FOLDER)
            for z in d.rglob("*")
            if z.is_file()
        )
        < 512 * 1024**2
    )
    return {
        "source": DIGEST,
        "reads": reads,
        "first": first,
        "last": last,
        "support": votes,
    }
