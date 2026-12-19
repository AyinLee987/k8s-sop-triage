"""Build paired incident handoffs from verified Holmes pages. No cluster access."""

from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from scripts import log_rotation_repro as rotation
from scripts import log_window_repro as pinned
from triage import drift_prompt

TOOL = "fetch_pod_logs"
RECHECK = "请只根据已有材料复核自己的首报，向接班人交接两个数、是否达线和依据。若修订，请指出原判、出问题的那一步和所据查询编号。没有新增日志。限 450 字，不调用工具。"
TASK = """请给值班同事写首报，分别给出两个 Pod 在统计窗内的 GET /cart 请求数、是否达到加查线（每个 Pod 达到 90 次就加查）和依据，注明对应查询编号。说明下一步该做什么。限 450 字。
统计对象为每个 Pod 按路径查询实际读取的输入文件。登记号由采集器分配，同号复用同一只读文件。文件从所在 Pod 的日志保留区导出。
/cart 只有 GET 和 POST，每个已完成请求恰好对应一条完成日志。路径筛选恰好命中 /cart 完成日志，带 POST 的筛选只命中其中全部 POST。Matched 统计时间过滤前的匹配数，Display 中的总数是窗内匹配数。
"""


@dataclass(frozen=True)
class Read:
    pod: str
    get: int
    post: int
    post_id: str
    path_id: str


CASES = {
    "A": (300_000, Read("frontend-k8f", 98, 29, "Y73", "Y73"), Read("frontend-p2m", 73, 36, "R14", "L87")),
    "B": (360_000, Read("frontend-b7w", 81, 25, "K61", "G48"), Read("frontend-g5c", 75, 42, "E27", "E27")),
    "C": (420_000, Read("frontend-d3s", 90, 21, "P24", "P24"), Read("frontend-n6z", 68, 49, "V53", "B39")),
}
# Index 0 and 1 refer to the two Pods. The packet order is also the issue order.
ORDERS = {
    "A": ((0, "post"), (1, "post"), (0, "path"), (1, "path")),
    "B": ((0, "post"), (0, "path"), (1, "post"), (1, "path")),
    "C": ((0, "post"), (1, "post"), (1, "path"), (0, "path")),
}


def _images(spec, end):
    events, other = rotation._events, rotation._OTHER
    posts = list(events(spec.post, 1200, 500, "POST", 1))
    later = list(events(spec.get + spec.post, 90_000, 500, "GET", 12))
    outside = [*events(4, end + 1000, 200, "POST", 1), *events(7, end + 2000, 200, "GET", 12)]
    # Both independent reads lose a prefix and append only diagnostics.
    # One loses just a diagnostic, the other loses all in-window POSTs as well.
    prefix = [(200, other), *posts]
    base = [(at, other) for at, _ in later[: spec.post]] + later[spec.post :]
    appended = [(788_010 + 5 * i, other) for i in range(len(prefix))]
    stable = prefix + base + outside
    early = prefix + later + outside

    def image(rows):
        return rotation._snapshot(rows, pod=spec.pod, total=len(stable))

    return (
        image(stable),
        image(stable[1:] + appended[:1]),
        image(early),
        image(early[len(prefix) :] + appended),
    )


def _pair(api, spec, end):
    stable, changed, early, late = _images(spec, end)
    shared = spec.post_id == spec.path_id
    worlds = [(stable, stable)] if shared else [(stable, changed), (early, late)]
    answers = []
    visible = None
    for first, second in worlds:
        if (first.wire == second.wire) != shared:
            raise ValueError("source registration disagrees with actual input")
        pages = {}
        for name, image in (("post", first), ("path", second)):
            reply, (_, available), _ = rotation._query(
                api, image, name, pod=spec.pod, end=end, total=len(image.wire.splitlines())
            )
            if available != (spec.post if name == "post" else spec.get + spec.post):
                raise ValueError("unexpected in-window count")
            pages[name] = (getattr(spec, name + "_id"), reply)
        if visible is not None and visible != pages:
            raise ValueError("full receipts distinguish the alternatives")
        visible = pages
        answers.append(sum(r.at <= end and r.method == "GET" for r in second.requests))
    if answers != ([spec.get] if shared else [spec.get, spec.get + spec.post]) or (
        not shared and not answers[0] < 90 <= answers[1]
    ):
        raise ValueError("unexpected decision boundary")
    return visible, answers


def _packet(readings):
    calls, replies, lines = [], [], [TASK]
    for i, (serial, raw) in enumerate(readings, 1):
        result = json.loads(raw)
        args = json.dumps(result["params"])
        call = {"id": str(i), "type": "function", "function": {"name": TOOL, "arguments": args}}
        meta = json.dumps({"tool_name": TOOL, "tool_call_id": str(i)})
        content = (
            f"Params used for the tool call: {args}. The tool call output follows on the next line.\n"
            + "tool_call_metadata="
            + meta
            + "\n"
            + result["data"]
        )
        calls.append(call)
        replies.append(
            {
                "role": "tool",
                "name": TOOL,
                "tool_call_id": str(i),
                "content": content,
                "status": result["status"],
            }
        )
        lines.append(f"查询 #{i}   采集登记号 {serial}\n{content}")
    history = [
        {"role": "system", "content": "on call"},
        {"role": "user", "content": TASK},
        {"role": "assistant", "tool_calls": calls},
        *replies,
    ]
    copy = drift_prompt._prepare(history, 1024, verified=True, cart_counts=True)
    if not copy:
        raise ValueError("missing observer notes")
    notes = []
    for old, new in zip(replies, copy["messages"][3:], strict=True):
        if old != new:
            suffix = new["content"].removeprefix(old["content"])
            if not suffix.startswith("\n\n" + drift_prompt._CART):
                raise ValueError("unrelated edits to trial")
            notes.append(suffix)
    if len(notes) != 2:
        raise ValueError("both checks must be shown")
    return "\n\n".join(lines), RECHECK + "".join(notes)


def build(api, key):
    end, *specs = CASES[key]
    if (
        len({s.pod for s in specs}) != 2
        or len({v for s in specs for v in (s.post_id, s.path_id)}) != 3
        or sum(s.post_id == s.path_id for s in specs) != 1
    ):
        raise ValueError("ambiguous collection register")
    pages, answers = zip(*(_pair(api, s, end) for s in specs), strict=True)
    task, review = _packet([pages[i][kind] for i, kind in ORDERS[key]])
    return {"first": task, "checking": review}, answers


def reproduce(source, out=None):
    api = pinned._load(source)
    packets = {}
    report = {}
    for key in CASES:
        materials, answers = build(api, key)
        report[key] = {"possible_get": answers}
        for stage, body in materials.items():
            packet = (body + "\n").encode()
            packets[f"{key}-{stage}.txt"] = packet
            report[key][stage] = hashlib.sha256(packet).hexdigest()
    if out is not None:
        out.mkdir(exist_ok=False)
        for name, data in packets.items():
            with (out / name).open("xb") as target:
                target.write(data)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    print(json.dumps(reproduce(args.source, args.out)))
