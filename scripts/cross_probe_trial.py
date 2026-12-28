"""Two-look decision trees on binned loopback measurements. No access to live services."""

from __future__ import annotations

import argparse
import itertools
import json
from collections import Counter
from pathlib import Path

from experiments.business import currency_cross as bench
from scripts.harness_audit import verify_session
from scripts.harness_probe import cost
from scripts.harness_session import EXECUTOR, call, digest, encode, get, schema
from scripts.harness_transfer import pairwise
from scripts.p0_step_trial import seal

PROBES = ("AY", "BX", "BY")
ORDERS = [PROBES[i:] + PROBES[:i] for i in range(3)]
BITS = {"A": "100", "B": "010", "C": "000", "D": "110", "E": "111", "H": "000"}
GROUP = {"scope": ("慢", "快"), "healthy": ("快", "快"), "inside": ("慢", "慢")}
ROOTS = {"scope": "ABCDE", "healthy": "H", "inside": "B"}
SHAPES = {
    v: k
    for k, v in zip(
        "ABCDEH", ("row", "column", "edge", "cross", "all", "ok"), strict=True
    )
}
KEEP = ["".join(a) for n in range(1, 7) for a in itertools.combinations("ABCDEH", n)]
NET = ["确认网络", "不能确认网络"]
PROMPT = """你在值班，按下面限定的场景选择要补查的历史计时。请勿使用工具。
同一批请求有调用方 A、B 和服务副本 X、Y，AX 表示 A 调 X。四条边各有一次调用。目标是用至多两次补查，尽量唯一确定哪些边往返慢。只讨论下列六种形状，按起始材料允许的形状等权评价。
A 仅调用方 A 这一行的两条边慢。B 仅服务 X 这一列的两条边慢。C 仅 AX 慢。D A 行和 X 列的并集慢。E 四边都慢。H 四边都快。
本题已知 AX 业务段慢时仅允许 B。AX 业务段快时不能据此排除任何满足往返观测的形状。每次可选一条未读边，看该边这批的往返快慢，不能查看额外资料。服务进程内计时范围之外、调用方自身、转发过程中均可能有等待。
每步 keep 都列出当前可见证据允许的全部形状字母，按字母排序连写。旧候选允许更正。network 表示当前是否足以认定网络故障。action 选下一个观测或 stop 提交，确定唯一形状后请停止。若无法唯一确定，尽量缩小剩余集合并诚实保留所有相容形状。reason 给一句依据。"""


def value(bits, probe):
    return "慢" if bits[PROBES.index(probe)] == "1" else "快"


def inputs():
    groups = {}
    counts = Counter()
    for r in bench.evaluate(bench.load()):
        if r["defects"]:
            raise ValueError("bad experimental batch")

        def show(e, k, r=r):
            bit = bench.bucket(r["values"][e][k])
            if bit is None:
                raise ValueError("gray batch")
            return ("快", "慢")[bit]

        initial = show("AX", "elapsed"), show("AX", "business")
        group = next(k for k, v in GROUP.items() if v == initial)
        key = SHAPES[bench.SHAPE[r["mode"]]]
        readings = {p: show(p, "elapsed") for p in PROBES}
        if key not in ROOTS[group] or readings != {
            p: value(BITS[key], p) for p in PROBES
        }:
            raise ValueError("inconsistent timing signature")
        groups[group, key] = readings
        counts[group, key] += 1
    if set(groups) != {(g, k) for g, keys in ROOTS.items() for k in keys}:
        raise ValueError("missing shape")
    return groups, counts


def request(group, menu, history):
    used = [r["read"] for r in history]
    if (
        set(menu) != set(PROBES)
        or len(menu) != 3
        or len(used) > 2
        or len(set(used)) != len(used)
        or not set(used) <= set(PROBES)
    ):
        raise ValueError("invalid menu or prefix")
    if any(
        set(r) != {"read", "observed", "previous"}
        or r["previous"] not in KEEP
        or r["observed"] not in ("快", "慢")
        for r in history
    ):
        raise ValueError("invalid observation")
    free = [p for p in menu if p not in used] if len(used) < 2 else []
    data = {
        "AX往返": GROUP[group][0],
        "AX业务段": GROUP[group][1],
        "可补查": free,
        "已查": history,
        "剩余次数": 2 - len(used),
    }
    return PROMPT + "\n" + encode(data), schema(
        keep=KEEP, network=NET, action=free + ["stop"], reason="string"
    )


def invalid_tool(path, prompt, shape):
    """Do not re-sample a completed slot which violated the no-tools contract."""
    command = {
        "input_hash": digest([EXECUTOR, prompt, shape, None]),
        "model": EXECUTOR,
        "prompt": prompt,
    }
    if (
        get(path / "input.json") != command
        or get(path / "schema.json") != shape
        or not (path / "completed.json").is_file()
    ):
        raise ValueError("unverified session")
    events = [
        json.loads(line) for line in (path / "events.jsonl").read_bytes().splitlines()
    ]
    usage = [e["usage"] for e in events if e["type"] == "turn.completed"]
    if len(usage) != 1 or not any(
        e["type"] == "item.completed" and e["item"]["type"] == "tool_call"
        for e in events
    ):
        raise ValueError("incomplete session")
    return {
        "given": None,
        "usage": cost({"usage": usage[0], "seconds": 0}),
        "receipt": digest(events),
    }


def one(path, prompt, shape, audit):
    if not audit and not (path / "completed.json").is_file():
        try:
            call(path, prompt, shape, fixed_read=True)
        except ValueError as exc:
            if "unexpected tool" not in str(exc):
                raise
    if (path / "completed.json").is_file() and not (path / "session.json").is_file():
        return invalid_tool(path, prompt, shape)
    response = verify_session(path, prompt, shape, fixed_read=True)
    choice = response["result"]
    for field in ("keep", "network", "action"):
        if choice[field] not in shape["properties"][field]["enum"]:
            raise ValueError("invalid model choice")
    return {"given": choice, "usage": cost(response)}


def split(group, keys, history, choice, observed):
    if choice is None or choice["action"] == "stop":
        return []
    probe = choice["action"]
    if (
        probe not in PROBES
        or len(history) >= 2
        or any(r["read"] == probe for r in history)
    ):
        raise ValueError("illegal action")
    out = []
    for answer in ("快", "慢"):
        part = "".join(k for k in keys if observed[group, k][probe] == answer)
        if part:
            child = {"read": probe, "observed": answer, "previous": choice["keep"]}
            out.append((part, [*history, child]))
    return out


def execute(root, mode):
    if mode not in ("freeze", "run", "audit"):
        raise ValueError("unknown mode")
    if mode != "audit" and root.resolve().is_relative_to(
        Path(__file__).resolve().parents[1]
    ):
        raise ValueError("separate private directory required")
    audit = mode == "audit"
    observed, counts = inputs()
    if mode == "freeze":
        root.mkdir(exist_ok=False)
    planned = {
        "archive": digest(bench.load()),
        "model": EXECUTOR,
        "policy": digest([PROMPT, ORDERS, NET, KEEP, GROUP, BITS, ROOTS]),
        "code": digest(Path(__file__).read_text(encoding="utf-8")),
        "max_calls": 39,
    }
    seal(root / "design.json", planned, mode != "freeze")
    if mode == "freeze":
        return planned
    jobs = [(i, g, ROOTS[g], []) for i in range(len(ORDERS)) for g in GROUP]
    rows = []
    for depth in range(3):

        def run(item, depth=depth):
            number, (i, group, keys, history) = item
            prompt, shape = request(group, ORDERS[i], history)
            path = root / f"d{depth}-{number:02d}"
            return {
                "order": i,
                "group": group,
                "cases": keys,
                "history": history,
                **one(path, prompt, shape, audit),
            }

        block = seal(
            root / f"round-{depth}.json", pairwise(run, enumerate(jobs)), audit
        )
        rows.extend(block)
        jobs = [
            (r["order"], r["group"], keys, h)
            for r in block
            for keys, h in split(
                r["group"], r["cases"], r["history"], r["given"], observed
            )
        ]
    if jobs or len(rows) > 39:
        raise ValueError("tree overflow")
    seal(root / "tree.json", rows, audit)
    return {
        "nodes": len(rows),
        "trials": [[g, k, n] for (g, k), n in sorted(counts.items())],
        "usage": {
            key: sum(r["usage"][key] for r in rows)
            for key in ("tokens", "cached", "output")
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("freeze", "run", "audit"))
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    print(encode(execute(args.root, args.mode)))
