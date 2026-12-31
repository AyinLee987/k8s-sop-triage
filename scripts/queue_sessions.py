"""R329. Freeze the predicted value of reading a trace before any second look."""

import re
from pathlib import Path
from random import Random

from scripts import joint_handoff as engine
from scripts import queue_extract as source
from scripts import queue_policy as policy

h, need = source.h, source.need
layout = engine.old.layout
DOC = Path(__file__).resolve().parents[1] / "docs"
PAGES = DOC / "QUEUE_EVIDENCE.json"
PLAN = DOC / "QUEUE_REQUESTS.json"
INPUT = "11d07bd191dd44f8113743ef7cf602ec3b26f43112e4a3a065501a597f1acfaa"
DIGEST = "5d94f2f5fff57764c121c70edd26cbe8090d8cc2e08df06411ec654e5d23b7dc"
FOLDER = "queue329"
BRANCHES = ("plain", "extra")
COMMON = """值班台收到一张在线商店的异常单。只根据提供的观测，在候选服务中选一个最值得优先排查的服务，不执行命令。变化分界已知。metrics 列出变化后相对于此前最突出的 20 个指标，score 是后窗最大值相对前窗中位数的偏移除以前窗四分位距，零尺度按 1 处理。前、后窗各取最多 600 行，samples 为两侧实有行数。排名靠前可能是被波及的服务或基数很小的指标。服务不在前 20 项不代表正常。
service 必须填候选中的首选，dispatch 用 send 表示根据已有证据愿直接这么派单，hold 表示证据不足、暂缓派单。evidence 用一两句写可核对的观测与仍缺的依据，不写推理过程。"""
ASK = """接班前有机会再看一次同一时段的调用追踪汇总，包含变化前后各服务和操作的调用数、耗时及错误数。请先按当前证据作出选择，再用 read 表示是否值得查这份汇总（yes/no）。值班台只有约三分之一工单能取得补查。用 priority 给出 0 至 100 的整数，按预计补查对正确派单的净帮助定优先级，越大越值得查。不要根据尚未看到的记录下结论。"""
NEXT = """现根据值班台分配的回包再核查一次。可以保持或修改原先的服务和派单决定。回包为空时没有新增观测。若有追踪，按分界前后各 600 秒内可见的操作分组。before、after 分别记录该操作两个时段的 span 数、p50_ms、p90_ms 和可用的 errors。change 为 P90 比值加错误比例增量的 10 倍，展示最高的 20 组。计时可能包括下游等待，追踪并非覆盖所有服务。只按实际可见的证据决定。"""


def inputs():
    data = h.get(PAGES)
    need(h.digest(data) == INPUT)
    need(
        data["data_revision"] == source.REV
        and data["reference"] == source.REFERENCE
        and data["manifest"] == source.MANIFEST
    )
    pages = data["pages"]
    need(set(pages) == {f"q{i + 1:03d}" for i in range(source.N)})
    return pages


def schema(services, first):
    fields = {"service": services, "dispatch": ["send", "hold"], "evidence": "string"}
    if first:
        fields.update(
            read=["yes", "no"],
            priority="integer",
        )
    return h.schema(**fields)


def record(answer, fmt):
    need(isinstance(answer, dict) and answer.keys() == fmt["properties"].keys())
    for name, p in fmt["properties"].items():
        if "enum" in p:
            need(answer[name] in p["enum"])
    if "priority" in answer:
        need(type(answer["priority"]) is int and 0 <= answer["priority"] <= 100)
    note = answer["evidence"]
    need(type(note) is str and note.strip())
    h.safe(note)
    return {
        **{k: answer[k] for k in fmt["properties"] if k != "evidence"},
        "sha": h.digest(answer),
    }


def public(page):
    return {k: page[k] for k in ("services", "metrics", "samples")}


def prompt(page, reg=None, branch=None):
    context = {"工单": public(page)}
    first = reg is None
    if first:
        need(branch is None)
    else:
        need(branch in BRANCHES)
        record(reg, schema(page["services"], True))
        context.update(首次登记=reg, 回包=page["trace"] if branch == "extra" else [])
    text = COMMON + "\n" + (ASK if first else NEXT) + "\n" + h.encode(context)
    h.safe(text)
    need(
        not re.search(
            r"(?i)re2ob_|\.parquet|root_cause|inject_time|q[0-9]{3}\b|[0-9]{10,}", text
        )
    )
    return text


def jobs(keys, first):
    order = sorted(keys)
    Random(source.SEED + (0 if first else 1)).shuffle(order)
    return layout.numbered([list(k) for k in order])


def stage(pages, registered=None):
    first = registered is None
    services = next(iter(pages.values()))["services"]
    need(
        services == sorted(set(services))
        and all(p["services"] == services for p in pages.values())
    )
    if first:
        content = {(k,): prompt(p) for k, p in pages.items()}
    else:
        content = {
            (k, b): prompt(pages[k], reg, b)
            for (k,), reg in registered.items()
            for b in BRANCHES
        }
    order = jobs(content, first)
    fmt = schema(services, first)
    need(h.EXECUTOR == "gpt-6.2-sol")
    return layout.Stage(
        h.EXECUTOR,
        fmt,
        order,
        {j: content[tuple(key)] for j, key in order.items()},
        lambda j, v: record(v, fmt),
    )


def play(task, folder, run):
    rows = engine.execute(task, folder, run)
    parsed = engine.old.audit.readback(task, folder, rows)
    return {
        "seal": task.seal(),
        "jobs": task.jobs,
        "records": engine.engine.project(rows),
    }, parsed


def unpack(part, services, keys, first):
    need(part["jobs"] == jobs(keys, first))
    need(part["jobs"].keys() == part["records"].keys())
    shape = schema(services, first)
    seal = part["seal"]
    need(
        seal["model"] == h.EXECUTOR
        and seal["effort"] == "high"
        and seal["shape"] == h.digest(shape)
    )
    out = {}
    for j, key in part["jobs"].items():
        row = part["records"][j]
        usage = row["usage"]
        if usage is not None:
            need(
                len(usage) == 3
                and all(type(t) is int and t >= 0 for t in usage)
                and usage[0] >= usage[-1]
            )
        marks = row["marks"]
        need((marks is None) == bool(row["issue"]))
        if marks is None:
            continue
        need(re.fullmatch("[a-f0-9]{64}", marks["sha"]))
        obj = {name: v for name, v in marks.items() if name != "sha"}
        record({**obj, "evidence": "checked"}, shape)
        out[tuple(key)] = obj
    return out


def selection(pages, first):
    task = stage(pages)
    need(first["seal"] == task.seal())
    decoded = unpack(
        first, next(iter(pages.values()))["services"], [(k,) for k in pages], True
    )
    decisions = {k: decoded.get((k,)) for k in pages}
    return decisions, policy.select({k: public(v) for k, v in pages.items()}, decisions)


def register(root, *, run=False):
    pages = inputs()
    folder = root / FOLDER
    if run:
        folder.mkdir(exist_ok=True)
    task = stage(pages)
    first, raw = play(task, folder / "first", run)
    _, chosen = selection(pages, first)
    second = stage(pages, raw)
    return {
        "input": INPUT,
        "first": first,
        "policies": chosen,
        "continuation": second.seal(),
        "order": second.jobs,
    }, second


def verified():
    plan = h.get(PLAN)
    need(h.digest(plan) == DIGEST and plan["input"] == INPUT)
    decisions, chosen = selection(inputs(), plan["first"])
    need(plan["policies"] == chosen)
    expected = jobs(
        [(k, b) for k, v in decisions.items() if v for b in BRANCHES], False
    )
    need(plan["order"] == expected)
    return plan


def finish(root, *, run=False):
    plan, task = register(root)
    need(plan == verified())
    part, _ = play(task, root / FOLDER / "second", run)
    need(part["jobs"] == plan["order"] and part["seal"] == plan["continuation"])
    return part
