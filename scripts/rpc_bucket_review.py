"""R181. Isolated numerical review of one registered draft at a time."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from random import Random

from scripts import crossed_rpc_sessions as sessions
from scripts import rpc_bucket_handoffs as t
from scripts import rpc_bucket_score as author
from scripts import rpc_handoff_run as run

h, require = t.h, t.require
SCHEMA = h.schema(
    error="boolean", quote="string", explanation="string", change="boolean"
)
INTRO = """你是接班前的独立复核人。核对一份 RPC 交接中的数值论据，包括作者假设的例子。只报告可由所给材料证明的数值矛盾。如果找到多处，取稿中最早一处。不要因例子是假设、结论未定、建议不足或措辞偏好报错。只看当前材料，不猜后续。
问题：在本窗该调用方向指定服务副本发出的成功请求中，是否严格超过一半的请求在处理函数外用了超过 50 毫秒？每个请求一次尝试，一个嵌套于全程的处理区间。处理外耗时等于同笔客户端全程减服务处理时长。客户端计数仅为这些目标请求，服务端为该副本该方法已采到的成功请求，可含其他调用方。没有核验结果时目标采集覆盖程度未知。各档计数是严格超过相应毫秒值的累计次数。"""
ASK = """只输出规定 JSON。error 表示是否有确凿数字错误。若有，quote 逐字引用包含这个错误的唯一一段连续原文，explanation 给出可复核的矛盾及应有的数字或范围。若无，quote 填“无”，explanation 简述检查依据。change 仅当首行的三选一结论需要改变时为 true。"""
ARMS = ("direct", "bins")


def jobs(arm):
    require(arm in ARMS)
    items = [(slot, stage) for slot in t.design() for stage in (1, 2, 3)]
    Random(20261231810 + ARMS.index(arm)).shuffle(items)
    return items


def bins(n, above):
    previous, start = n, 0
    parts = []
    for key in sorted(above):
        label = f"≤{key}" if start == 0 else f"({start},{key}]"
        parts.append(f"{label} 有 {previous - above[key]} 笔")
        previous, start = above[key], key
    return "，".join([*parts, f">{start} 有 {previous} 笔"])


def prompt(record, first, stage, note, arm):
    levels, _ = t.available(first, stage)
    evidence = t.pages(record, first)[:stage]
    require(arm in ARMS)
    if arm == "bins":
        n, c, m, s = t.histogram(record, levels)
        evidence.append(
            "把已给累计数换成互斥档，单位毫秒。客户端"
            + bins(n, c)
            + "。服务端"
            + bins(m, s)
            + "。请逐档核算举例能否放入这些计数，同时核算差值及数量。"
        )
    return "\n".join([INTRO, "可用材料", *evidence, "交接原稿", note, ASK])


def packets(archive, arm):
    require(h.EDITOR == "gpt-6.3-astra")
    records = run.material()
    original = run.perform(archive, "audit", t)
    require(author.project(original) == h.get(author.FILE))
    result = []
    plan = t.design()
    for slot, stage in jobs(arm):
        i, first = plan[slot]
        text = original[slot]["answer"]["notes"][stage - 1]
        msg = prompt(records[i - 1], first, stage, text, arm)
        h.safe(msg)
        result.append((msg, text))
    return result


def perform(archive, base, arm, mode):
    require(mode in ("pilot", "rest", "audit"))
    packets_for_run = packets(archive, arm)
    folder = base / arm
    ticket = [h.digest([msg, SCHEMA, h.EDITOR, "high"]) for msg, _ in packets_for_run]
    if mode == "pilot":
        folder.mkdir(parents=True, exist_ok=False)
        h.put(folder / "frozen.json", ticket)
    require(h.get(folder / "frozen.json") == ticket)

    def one(index, execute):
        path = folder / f"s{index + 1:02}"
        msg, note = packets_for_run[index]
        if execute:
            h.call(path, msg, SCHEMA)
        entry = sessions.verify(path, msg, SCHEMA, h.EDITOR)
        result = entry["result"]
        require(result["error"] or result["quote"] == "无")
        linked = (
            result["error"]
            and note.count(result["quote"]) == 1
            and result["quote"] != "无"
        )
        if execute:
            print(index + 1, "verified", flush=True)
        usage = entry["usage"]
        cost = [
            usage["input_tokens"],
            usage.get("cached_input_tokens", 0),
            usage["output_tokens"],
        ]
        return {**result, "linked": linked, "cost": cost}

    first = one(0, mode == "pilot")
    if mode == "pilot":
        return [first]
    with ThreadPoolExecutor(max_workers=4) as pool:
        return [
            first,
            *pool.map(lambda n: one(n, mode == "rest"), range(1, len(ticket))),
        ]
