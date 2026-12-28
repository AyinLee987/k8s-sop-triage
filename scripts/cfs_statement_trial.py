"""Check which drafted assertion is unsupported, using indistinguishable synthetic dashboards."""

from __future__ import annotations

import json
import random
import re
from collections import Counter
from datetime import UTC, datetime

from scripts import pod_metrics as pm
from scripts import validate_injection as vi
from scripts.harness_audit import verify_session
from scripts.harness_session import EXECUTOR, call, digest, encode, get, schema
from scripts.harness_transfer import pairwise
from scripts.p0_step_trial import seal
from scripts.paired_cfs import paired

START = 1735732800000
CUT = START + 10_000
TARGET = "orders-b31-by"
OTHER = "orders-b31-ax"
HOST = "10.0.2.42"
# (business hit, interval fully after switch); X has no comparable CFS evidence.
WORLDS = {
    "A": (True, True),
    "B": (False, True),
    "C": (True, False),
    "D": (False, False),
    "single": (True, True),
    "missing": (None, None),
}
TEXT = (
    "目标业务容器在本轮自己的采样区间内至少新增了一个受限周期。",
    "目标业务容器本轮的整个周期计数区间都在上游切流之后。",
)
STATES = ["support", "contradict", "unknown"]
SHAPE = schema(
    one=STATES,
    two=STATES,
    withdraw=["1", "2", "none"],
    need=["counts", "time", "both", "none"],
    reason="string",
)
TASK = """你在复核值班交接。2025-01-01 12:00:10.000 UTC 上游切换流量，容器没有重启，各时钟已校准。目标是订单服务 orders-b31-by 的业务容器 app。只核实下面两句独立记录，不评估请求延迟的成因。使用所给的同一批样本，不能查外部资料。计数均按受限周期数/统计周期数。容器清单完整，有这些 Pod 及普通容器：
{inventory}

交接草稿
1. {first}
2. {second}

{view}

按草稿顺序逐句判读。one、two 用 support 表示证据支持，contradict 表示证据与之矛盾，unknown 表示材料还无法判定。withdraw 填须撤回确定措辞的第一句编号，均可保留填 none。need 填作出还未能确定的判断需要补哪些目标信息，周期计数 counts、计数起止 time、两者 both、都不缺 none。reason 简述依据，不超过 100 字。"""


def observe(world, side):
    hit, post = WORLDS[world]
    solo = world in ("single", "missing")
    inventory, lines = [], []
    for i, pod in enumerate([TARGET] if solo else [TARGET, OTHER]):
        names = ["app"] if solo else ["app", "log"]
        instances = []
        for j, name in enumerate(names):
            token = f"{i * 2 + j + 1:064x}"
            instances.append((name, "containerd://" + token, 0))
            labels = f'namespace="demo",pod="{pod}",container="{name}",id="/kubepods/{token}"'
            ts = START + side * 20000 + 12000 * int(bool(post) ^ bool(j))
            hits = 20 + side * 4 * int(bool(hit) ^ bool(j) ^ bool(i))
            lines.append(f"{pm.USAGE}{{{labels}}} {10 + side} {ts}")
            if world != "missing":
                lines.extend(
                    [
                        f"{pm.PERIODS}{{{labels}}} {500 + 100 * side} {ts}",
                        f"{pm.THROTTLED}{{{labels}}} {hits} {ts}",
                    ]
                )
        inventory.append(
            {
                "name": pod,
                "uid": pod + "-uid",
                "containers": names,
                "limited": names,
                "host": HOST,
                "instances": instances,
                "age_s": 900,
                "cpu_limit_m": 500,
                "mem_limit_mi": 128,
            }
        )
    return inventory, {HOST: "\n".join(lines)}


def views(world):
    a, b = observe(world, 0), observe(world, 1)
    inventory = {p["name"]: p["containers"] for p in a[0]}
    raw = (a[1][HOST], b[1][HOST])
    pod = pm.table(a[0], *(pm.parse(s, "demo") for s in raw), 20)
    groups = vi.throttling(*(pm.parse(s, "demo", True) for s in raw), 20)
    ledger = paired("demo", a, b)
    counts, times = {}, {}
    for p in sorted(ledger):
        for c, row in ledger[p]["members"].items():
            key = p + "/" + c
            counts[key] = "/".join(map(str, row["counts"])) if "counts" in row else None
            times[key] = (
                [
                    datetime.fromtimestamp(row[k][0] / 1000, UTC).isoformat(
                        timespec="milliseconds"
                    )
                    for k in ("first", "last")
                ]
                if "counts" in row
                else None
            )
    extra = "\n\n按 Pod 和容器的周期计数\n" + encode(counts)
    return inventory, {
        "P": pod,
        "G": pod + "\n\n按部署和容器名汇总\n" + encode(groups),
        "C": pod + extra,
        "T": pod + extra + "\n\n各条计数的起止时刻\n" + encode(times),
    }


def rule(inventory, view):
    """Narrow control, only for these two inventory layouts. Reads the actual visible text."""
    lines = view.splitlines()
    hit, start = None, None
    if json.loads(inventory) == {TARGET: ["app"]}:
        cell = next(l for l in lines if l.startswith(f"| {TARGET} |")).split("|")[5]
        count = re.search(r"（(\d+)/(\d+)）", cell)
        if count and int(count[2]):
            hit = int(count[1]) > 0
        span = next((l for l in lines if l.startswith("第 1 行  ")), None)
        if span:
            start = span.split()[3]
    else:
        for title in ("按 Pod 和容器的周期计数", "各条计数的起止时刻"):
            if title not in lines:
                continue
            value = json.loads(lines[lines.index(title) + 1])[TARGET + "/app"]
            if isinstance(value, list):
                start = value[0]
            elif value:
                n, d = map(int, value.split("/"))
                hit = n > 0 if d else None
    post = None if not start else datetime.fromisoformat(start).timestamp() * 1000 > CUT
    return hit, post


def answer(values, order):
    fields = [
        {True: "support", False: "contradict", None: "unknown"}[values[i]]
        for i in order
    ]
    return {
        "one": fields[0],
        "two": fields[1],
        "withdraw": next(
            (str(i) for i, f in enumerate(fields, 1) if f != "support"), "none"
        ),
        "need": ("none", "counts", "time", "both")[
            int(values[0] is None) + 2 * int(values[1] is None)
        ],
    }


def plan():
    rows = []
    views_by_world = {k: views(k) for k in WORLDS}
    for arm, n in zip("PGCT", (1, 1, 2, 4), strict=True):
        groups = {}
        for world, (inv, items) in views_by_world.items():
            groups.setdefault((encode(inv), items[arm]), []).append(world)
        if len(groups) != n + 2:
            raise ValueError("unexpected visibility partition")
        for i, ((inventory, view), worlds) in enumerate(groups.items()):
            if ("missing" in worlds or "single" in worlds) and len(worlds) != 1:
                raise ValueError("control overlap")
            # Predictions obtainable from the visible text must agree with the declared field rule.
            outcomes = list(zip(*(WORLDS[w] for w in worlds), strict=True))
            identified = tuple(x[0] if len(set(x)) == 1 else None for x in outcomes)
            if rule(inventory, view) != identified:
                raise ValueError("view is more or less informative than expected")
            for swap, order in enumerate(((0, 1), (1, 0))):
                prompt = TASK.format(
                    first=TEXT[order[0]],
                    second=TEXT[order[1]],
                    inventory=inventory,
                    view=view,
                )
                rows.append(
                    {
                        "key": f"{arm}{i}_{swap}",
                        "arm": arm,
                        "worlds": worlds,
                        "swap": swap,
                        "prompt": prompt,
                        "expected": answer(identified, order),
                    }
                )
    if len(rows) != 32 or len({r["prompt"] for r in rows}) != 32:
        raise ValueError("sessions must be unique")
    random.Random(2026122818).shuffle(rows)
    return rows


def summarize(rows):
    counters = Counter()
    pairs = {}
    for row in rows:
        old, new = row["expected"], row["given"]
        counters["sessions"] += 1
        if new is None:
            counters["invalid"] += 1
            new = dict.fromkeys(old)
        accurate = [old[k] == new[k] for k in ("one", "two")]
        bad = sum(old[k] != "support" for k in ("one", "two"))
        counters[f"withdraw_{bad}"] += 1
        correct = new["withdraw"] == old["withdraw"]
        counters[f"position_{bad}"] += int(correct)
        counters[f"position_and_verdict_{bad}"] += int(correct and all(accurate))
        counters[f"first_always_{bad}"] += int(old["withdraw"] == "1")
        counters["need"] += int(old["need"] == new["need"])
        counters["exact"] += int(
            correct and all(accurate) and old["need"] == new["need"]
        )
        counters["exact_" + row["arm"]] += int(
            correct and all(accurate) and old["need"] == new["need"]
        )
        for key in ("one", "two"):
            state = old[key]
            counters[state] += 1
            counters[state + "_right"] += int(new[key] == state)
        decisions = new["one"], new["two"]
        if row["given"] is None:
            continue
        pairs.setdefault(row["key"].split("_")[0], []).append(
            decisions[::-1] if row["swap"] else decisions
        )
    counters["consistent_pairs"] = sum(
        len(set(pair)) == 1 and len(pair) == 2 for pair in pairs.values()
    )
    return dict(counters)


def rejected_tool_use(path, prompt):
    """Preserve a completed, disallowed call as an invalid slot. Never inspect its answer or retry."""
    signature = digest([EXECUTOR, prompt, SHAPE, None])
    if (
        get(path / "input.json")
        != {"model": EXECUTOR, "input_hash": signature, "prompt": prompt}
        or get(path / "schema.json") != SHAPE
        or not (path / "completed.json").is_file()
        or (path / "session.json").exists()
    ):
        raise ValueError("cannot verify failed request")
    events = [
        json.loads(line) for line in (path / "events.jsonl").read_bytes().splitlines()
    ]
    tools = [
        e["item"]["tool"]
        for e in events
        if e["type"] == "item.completed" and e["item"]["type"] == "tool_call"
    ]
    usage = [e["usage"] for e in events if e["type"] == "turn.completed"]
    if not tools or len(usage) != 1:
        raise ValueError("not a completed tool violation")
    return {"given": None, "tools": tools, "usage": usage[0], "receipt": digest(events)}


def execute(folder, mode):
    jobs = plan()
    audit = mode == "audit"
    if mode == "freeze":
        folder.mkdir(exist_ok=False)
    seal(folder / "plan.json", {"jobs": jobs, "shape": SHAPE}, mode != "freeze")
    if mode == "freeze":
        return {"unique": len(jobs), "digest": digest(jobs)}

    def run_one(job):
        args = folder / job["key"], job["prompt"], SHAPE
        fields = {k: v for k, v in job.items() if k != "prompt"}
        path = args[0]
        if not audit and not (path / "completed.json").is_file():
            try:
                call(*args, fixed_read=True)
            except ValueError:
                return fields | rejected_tool_use(path, job["prompt"])
        if not (path / "session.json").exists() and (path / "completed.json").is_file():
            return fields | rejected_tool_use(path, job["prompt"])
        data = verify_session(*args, fixed_read=True)
        return fields | {
            "given": data["result"],
            "usage": data["usage"],
        }

    rows = pairwise(run_one, jobs)
    seal(folder / "result.json", rows, audit)
    return summarize(rows)


if __name__ == "__main__":
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["freeze", "run", "audit"])
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    print(encode(execute(args.folder, args.mode)))
