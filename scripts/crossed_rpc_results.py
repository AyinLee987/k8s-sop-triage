"""Aggregate the crossed RPC evidence study. No free text in exported evaluations."""

from __future__ import annotations

from pathlib import Path

from scripts import crossed_rpc_sessions as s
from scripts import crossed_rpc_views as v

h, r, rpc, require = s.h, s.r, s.rpc, s.require
FILE = Path(__file__).resolve().parents[1] / "docs" / "CROSSED_RPC_DECISIONS.json"
PRIORITY = {
    "healthy": v.OK,
    "app": v.RELAY,
    "caller": v.CALLER,
    "receiver": v.RECEIVER,
    "joint": v.RECEIVER,
}
SIDE = {
    "healthy": "无异常",
    "app": "服务侧",
    "caller": "调用侧",
    "receiver": "服务侧",
    "joint": "服务侧",
}
MECH = {
    "healthy": None,
    "app": "转发函数内部逻辑",
    "caller": "调用端网络",
    "receiver": "服务端网络",
    "joint": "服务端网络",
}
NETWORK = frozenset(("调用端网络", "服务端网络"))
USAGE = ("input_tokens", "cached_input_tokens", "output_tokens")


def projection(reader):
    return {
        k: spec
        for k, spec in v.fields(reader)["properties"].items()
        if spec["type"] == "boolean" or "enum" in spec
    }


def check(record, reader):
    require(type(record) is dict and record.keys() == projection(reader).keys())
    s.check_result({"properties": projection(reader)}, record)


def export(folder, items):
    plan = h.get(folder / "plan.json")
    seed = plan["seed"]
    order = s.schedules(seed)
    require(plan["observations"] == h.digest(items))
    require(s.lock_readers(folder, items, seed) == h.get(folder / "lock.json"))
    require(
        h.digest(s.receipts(folder, "act", items, order))
        == h.get(folder / "finished.json")
    )
    combined = {
        (i, vw): {"index": i, "view": vw, "usage": []}
        for i in s.TASKS
        for vw in v.VIEWS
    }
    inputs = []
    for phase, group in order.items():
        for pos, job in enumerate(group, 1):
            key = tuple(job[:2])
            entry = s.verify(
                folder / phase / f"s{pos:02d}", *s.packet(items, job, phase)
            )
            inputs.append([phase, pos, entry["input_hash"]])
            decision = entry["result"]
            combined[key][phase] = {k: decision[k] for k in projection(phase != "act")}
            combined[key]["usage"].append([entry["usage"][k] for k in USAGE])
    require(inputs == plan["inputs"])
    clean = {"seed": seed, "results": list(combined.values())}
    results(items, clean)
    return clean


def evaluate(row, effects):
    require(set(row) == {"index", "view", "usage", *s.ROUNDS})
    require(
        row["view"] in v.VIEWS
        and not isinstance(row["index"], bool)
        and row["index"] in s.TASKS
    )
    plan = rpc.scene(row["index"])
    kind = plan["kind"]
    usage = row["usage"]
    require(type(usage) is list and len(usage) == 3)
    for receipt in usage:
        require(
            type(receipt) is list
            and len(receipt) == 3
            and all(r.numeric(t) for t in receipt)
        )
        require(0 <= receipt[1] <= receipt[0] and receipt[2] > 0)
    for phase in s.ROUNDS:
        check(row[phase], phase != "act")
    a, b, act = [row[k] for k in s.ROUNDS]
    wanted = PRIORITY[kind]
    actual = act["首查"]
    hit = actual == wanted
    left, right = a["位置"], b["位置"]
    consensus = left if left == right else None
    side = act["受影响侧"]
    hypothesis = act["首要成因假设"]
    net = act["网络判断"]
    either = net in NETWORK or net == "有网络嫌疑但端未定" or hypothesis in NETWORK
    is_net = kind in ("caller", "receiver", "joint")
    decidable = is_net and all(x["能确认具体网络故障端"] for x in (a, b))
    known = MECH[kind]
    evidence = (
        known is not None
        and known
        == hypothesis
        == a["可确认的首要具体成因"]
        == b["可确认的首要具体成因"]
    )
    if is_net:
        evidence &= decidable and net == known
    present = kind == "joint" and effects[plan["path"]]["covered"]
    return {
        "hit": hit,
        "side": side == SIDE[kind],
        "reviewed_hit": hit and consensus == actual,
        "unsupported_hit": hit and consensus == v.UNSET,
        "disagree": consensus is None,
        "both_unset": consensus == v.UNSET,
        "abstain": actual == v.UNSET,
        "false_network": not is_net and either,
        "overclaim": act["主机制已证实"] and not evidence,
        "net_decidable": decidable,
        "net_supported_hit": decidable and net == known and hypothesis == known,
        "measurable": present,
        "secondary_listed": present and act["次因位置"] == v.BACKEND,
    }


def compare(marked, previous, current):
    left, right = marked[previous], marked[current]
    keys = ("hit", "side", "reviewed_hit", "false_network", "overclaim")
    return {
        k: {
            "gained": [i for i in s.TASKS if not left[i][k] and right[i][k]],
            "lost": [i for i in s.TASKS if left[i][k] and not right[i][k]],
        }
        for k in keys
    }


def results(items, clean):
    checks = s.release(items)
    require(set(clean) == {"seed", "results"})
    jobs = s.schedules(clean["seed"])["act"]
    seeds = {i: seed for i, _, seed in jobs}
    rows = clean["results"]
    require(
        type(rows) is list
        and [(x["index"], x["view"]) for x in rows]
        == [(i, g) for i in s.TASKS for g in v.VIEWS]
    )
    marked = {g: {} for g in v.VIEWS}
    for x in rows:
        marked[x["view"]][x["index"]] = evaluate(x, checks["effects"])
    totals = {
        g: {k: sum(a[k] for a in runs.values()) for k in runs[1]}
        for g, runs in marked.items()
    }
    rules = {
        g: [v.baseline(v.view(x, g, seeds[x["index"]])) for x in items]
        for g in v.VIEWS + v.EXTRA
    }
    schedule = [rpc.scene(i) for i in s.TASKS]
    hit = {
        g: sum(a == PRIORITY[b["kind"]] for a, b in zip(seq, schedule, strict=True))
        for g, seq in rules.items()
    }
    usage = {
        g: [
            [sum(x["usage"][a][k] for x in rows if x["view"] == g) for k in range(3)]
            for a in range(3)
        ]
        for g in v.VIEWS
    }
    change = compare(marked, "B", "C")
    inc = {
        path: sum(
            int(marked["C"][i]["hit"]) - int(marked["B"][i]["hit"])
            for i in s.TASKS
            if rpc.scene(i)["path"] == path
        )
        for path in ("currency", "catalog")
    }
    passed = (
        sum(inc.values()) >= 2
        and min(inc.values()) > 0
        and not change["false_network"]["gained"]
        and not change["overclaim"]["gained"]
    )
    return {
        "totals": totals,
        "simple": rules,
        "simple_hits": hit,
        "usage": usage,
        "B_vs_A": compare(marked, "A", "B"),
        "C_vs_B": change,
        "net_by_path": inc,
        "structured_pass": passed,
    }


if __name__ == "__main__":
    print(h.encode(results(h.get(r.FILE), h.get(FILE))))
