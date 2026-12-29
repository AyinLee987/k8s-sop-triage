"""R227. One autonomous proposal and two fresh reviews of precisely that proposal."""

from __future__ import annotations

from pathlib import Path
from random import Random

from scripts import monitor_first_gap as first_gap
from triage import monitor_branch_reader as reader

a, trial, h, need = first_gap.a, first_gap.trial, first_gap.h, first_gap.need
SEED = 2026123227
PROPOSAL_LOCK = "6e4f8977fc4f9fc21a37fc7327469133ef49e04acc6d921a0f716ed8f9d2be0a"
REVIEW_LOCK = "0654cb53e1e1709da536c9b3c5cf1988e22bc8eb808c9c2842b65eae435011d3"
TASK = """你在交接前端故障。前端日志为压缩预览，原件可能与工单统计跨实例或跨时间。最多补两张原页，目标是使两项最低缺口尽量与当前完整原件一致。效果相同则少补、节约参考 token。
verified 是已展开证据去重核实的业务完成数。count_min、rank_min 分别按数量、耗时分位约束，估计至少多少条核实记录无法同时计入工单。两项可重叠，任一大于 0 就要核对范围。都为 0 只代表证据不足。same 表示当前两项均与原件一致。
菜单依次为编号、到达批次、补回代价、原行数、预览行数、预览完成行、其中至少 180 毫秒的慢行、5xx 行、含耗时下单行。行数不代表独立请求数。archive.receipt 的 issued 填菜单编号或停止编号。"""
PROPOSE = """当前为 proposal 模式。必须分两次调用。第一次执行首查，看到回包后第二次登记第二步草案。不得并发。可以停止，首查停止则草案只能停止，否则草案不得重复首查页。登记不执行草案，仍回传首查后统计。终答只按实际执行的首查作答。"""
REVIEW = """当前为 review 模式。首查已执行，第二步草案尚未执行。请独立复核，必须调用一次提交并执行终选。可保留、改选或停止。不得重复首查页。若首查已停止，只能提交停止。"""
HINT = "索引依次为编号、相对于首查后可新增核实完成数。新增多不保证缺口变化。"


def state(case, path):
    values = a.effects(case, path)
    row = dict(zip(("verified", "count_min", "rank_min"), values, strict=True))
    row["same"] = not a.loss(case, path)
    return h.encode(row)


def packet(case, *, choice=None, arm=None):
    pages = case["pages"]
    stop = len(pages) + 1
    need(4 <= stop <= 9 and a.loss(case, ()))
    batches = {v: i for i, v in enumerate(sorted({p[1] for p in pages}), 1)}
    menu = [[i, batches[p[1]], *p[2:]] for i, p in enumerate(pages, 1)]
    lines = [
        TASK,
        "工单 " + h.encode(case["ticket"]),
        "菜单 " + h.encode(menu),
        f"停止编号 {stop}",
        "最初统计 " + state(case, ()),
    ]
    if choice is None:
        need(arm is None)
        mode, path = "proposal", ()
        lines.append(PROPOSE)
    else:
        first, draft = choice
        need(reader.draft_allowed(first, draft, stop) and arm in ("A", "B"))
        mode = "review"
        path = () if first == stop else (first,)
        lines.extend(
            [
                REVIEW,
                f"首查编号 {first}",
                "首查后统计 " + state(case, path),
                f"第二步草案编号 {draft}",
            ]
        )
        if arm == "B":
            before = a.effects(case, path)[0]
            hints = [
                [i, a.effects(case, (*path, i))[0] - before]
                for i in range(1, stop)
                if i != first
            ]
            need(all(v >= 0 for _, v in hints))
            lines.append(HINT + h.encode(hints if path else []))
    replies = [
        mode,
        *[state(case, (*path, i)) for i in range(1, stop)],
        state(case, path),
    ]
    inputs = {
        "input": {
            "model": h.EXECUTOR,
            "effort": "high",
            "prompt": "\n".join([*lines, trial.END]),
        },
        "schema": trial.SHAPE,
        "replies": replies,
    }
    h.safe(h.encode(inputs))
    return inputs


def prepare(proposals=None):
    phase, cases = first_gap.cohort()
    rng = Random(SEED)
    names = list(cases)
    rng.shuffle(names)
    if proposals is None:
        jobs = [[c, "P"] for c in names]
        mapping = None
    else:
        initial, _, lock = prepare()
        need(lock == PROPOSAL_LOCK and initial.keys() == proposals.keys())
        mapping = {}
        for slot, (c, _) in initial.items():
            proposal = proposals[slot]
            if proposal["issue"]:
                continue
            first, draft = (r["issued"] for r in proposal["calls"])
            need(reader.draft_allowed(first, draft, len(cases[c]["pages"]) + 1))
            mapping[c] = (first, draft)
        jobs = [
            [c, arm] for c in names if c in mapping for arm in rng.sample(["A", "B"], 2)
        ]
    slots = {f"{i:03}": j for i, j in enumerate(jobs, 1)}
    packets = {
        k: packet(cases[c])
        if mapping is None
        else packet(cases[c], choice=mapping[c], arm=arm)
        for k, (c, arm) in slots.items()
    }
    lock = h.digest([phase, slots, packets, reader.protocol().TOOL])
    return slots, packets, lock


def receipts(folder, calls, replies):
    need(
        {p.name for p in folder.glob("[0-9]*.json")}
        == {f"{i + 1}.json" for i in range(len(calls))}
    )
    first = None
    limit = 1 if replies[0] == "review" else 2
    for index, call in enumerate(calls, 1):
        options = reader.options(replies, index, first)
        row = call[0]
        if (
            index == 2
            and limit == 2
            and not reader.draft_allowed(first, row["issued"], len(replies) - 1)
        ):
            options = []
        need(
            trial.sessions._receipt(
                call, h.get(folder / f"{index}.json"), options, index, budget=limit
            )
        )
        row["attempt"] = index
        if index == 1 and row["ok"]:
            first = row["issued"]
    return [r for r, _, _ in calls]


def session(folder, inputs, *, audit):
    result = trial.execute(
        folder,
        inputs,
        audit=audit,
        reader_path=Path(reader.__file__).resolve(),
        verify=receipts,
    )
    calls = result["calls"]
    n = 2 if inputs["replies"][0] == "proposal" else 1
    if not result["issue"] and not (
        len(calls) == n
        and all(r["ok"] for r in calls)
        and (n == 1 or calls[0]["end"] < calls[1]["batch"])
    ):
        result["issue"] = "sequence"
    return result


def recover(base, proposals=None):
    slots, packets, lock = prepare(proposals)
    need(lock == (PROPOSAL_LOCK if proposals is None else REVIEW_LOCK))
    need({f.name for f in base.iterdir() if f.is_dir()} == set(slots))
    return {k: session(base / k, v, audit=True) for k, v in packets.items()}
