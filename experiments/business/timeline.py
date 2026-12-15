"""Offline, cutoff-aware investigation of overlapping cart checkouts. V1 replay files are read-only."""
from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path

from . import challenge as v1

VERSION = "cart-timeline-v2"
PROMPT_REVISION = 3  # retries now attest the argument of the first, failed call
LIMIT = 4
UNKNOWN = "insufficient_evidence"
NORMAL = {"healthy", "readded", "retry_cleared", "retry_then_readded"}
METHODS = {
    "ledger": "session → 截至 as_of 同一会话全部扣款尝试，Declined 没有完成下单，也不应清空",
    "activity": "session → 客户端加购和回读，含保留窗口 since，窗口内完整",
    "trace": "request → 下单读取和首次清空 RPC，可能缺失清空记录，不包含异步重试",
    "capture": "request → 本次首次清空 RPC 的采集覆盖范围",
    "key": "首次 EmptyCart 的 id → checkoutservice 发出的请求入参 req.UserId 的匿名别名 session，不能证明存储实际写入",
    "retries": "首次失败的 EmptyCart 的 id → 首次请求入参 req.UserId 的匿名别名 session，"
               "及截至 as_of（含）的全部异步重试 attempts。重试复用此入参，不再扣款",
}
PROMPT = (
    "用户反馈下单后购物车里仍有商品。只评价截至 as_of（含）最近一次成功扣款的订单，"
    "另指出当时最近一次扣款尝试。所有 tick 共用一条模拟时间轴，工具只提供截至当时的记录。"
    "object 指证据支持的服务责任边界。checkoutservice 在扣款成功后应以本次 GetCart 相同的用户参数调用 EmptyCart。"
    "cartservice 负责响应清空请求，并在同会话回读时反映变更。不要推断具体存储层实现。"
    "无论首次清空成功还是失败，都先核对首次请求的 session，"
    "与下单读取的参数不一致就答 wrong_key，即使清空失败或后来重试也如此。"
    "只有清空失败才可能异步重试，attempts 为空只说明截至当时未重试。"
    "先区分新加购与旧商品残留，再判断清空调用是否生效。采样缺口或保留期不足时，"
    "如果无法区分多种原因就答 insufficient_evidence。同键返回成功却仍有旧商品只说明 ack_without_effect。"
    "failed_write 指同键清空调用失败且截至当时未成功重试。重试返回成功也需核对之后的回读，"
    "若仍可见旧商品则为 ack_without_effect。重试确认清空答 retry_cleared，随后又加购答 retry_then_readded。"
    "首次清空成功后重新加购答 readded。确认重新加购需清空成功后先读到空车，"
    "再成功加购并读到商品。看到加购却缺少中间空车回读时答 insufficient_evidence。"
    "正常、已恢复和证据不足时 object 均为 null。"
    "证据严格引用最近一次尝试和最近一次成功扣款（重合则去重）、该订单下单时的 GetCart、"
    "首次 EmptyCart（若可见）、一条对应的覆盖率或键或重试报告、activity 报告和截至当时最后一次回读。"
    "若判重新加购，还需引用加购前的空车回读及 AddItem。报告引用顶层 id 即可。"
)


@dataclass(frozen=True)
class Case:
    source: str
    retry: str = "none"
    readd: bool = False
    trace_gap: bool = False
    window_gap: bool = False


CASES = (
    Case("B00"), Case("B01"), Case("B02"), Case("B03"), Case("B04"),
    Case("B00", readd=True),
    Case("B03", retry="ok"), Case("B03", retry="ok", readd=True),
    Case("B03", retry="error"), Case("B03", retry="late"), Case("B03", retry="ack"),
    Case("B01", trace_gap=True), Case("B02", trace_gap=True),
    Case("B04", window_gap=True), Case("B00", readd=True, window_gap=True),
)


def diagnosis(case):
    if case.trace_gap or case.window_gap:
        return None, UNKNOWN
    if case.retry == "ok":
        return None, "retry_then_readded" if case.readd else "retry_cleared"
    if case.retry == "ack":
        return "cartservice", "ack_without_effect"
    if case.readd:
        return None, "readded"
    original = v1.lab.CASES[case.source]
    return original["object"], original["mechanism"]


def _digest(data):
    return sha256(v1._encode(data)).hexdigest()


def _scene(rng, flows, case):
    session = v1._token(rng)
    ledger, activity, sources = [], [], {}
    store = {op: {} for op in METHODS}
    store["ledger"][session] = ledger
    start = now = 0
    healthy = flows["B00"]
    provenance = {id(e): [case_id, e["event"]] for case_id, flow in flows.items() for e in flow}
    target = rng.randint(1, 3)
    # Each earlier order cleared its cart, possibly on retry. No later orders enter the query store.
    plans = [rng.choice((Case("B00"), Case("B03", retry="ok"))) for _ in range(target)]
    plans.append(case)
    after_cutoff = []
    for index, plan in enumerate(plans):
        flow = flows[plan.source]
        order = v1._token(rng)
        other = v1._token(rng)
        declines = rng.randint(0, 2)
        # Reserve independent ids/ticks for every possible slot. Removing a sampled
        # event cannot shift labels or leak the hidden variant through later ids.
        slots = []
        for _ in range(20):
            now += rng.randint(1, 2)
            slots.append({"id": v1._token(rng), "tick": now})
        decline_ids = {n: v1._token(rng) for n in (3, 12, 14)}
        key_id, retry_id = v1._token(rng), v1._token(rng)

        def event(slot, source, slots=slots, **fields):
            row = {**slots[slot], "method": source["method"], "status": source["status"], **fields}
            if "lines" in source:
                row["lines"] = source["lines"]
            sources[row["id"]] = provenance[id(source)]
            return row

        def decline(slot, slots=slots, event=event, decline_ids=decline_ids):
            request = decline_ids[slot]
            ledger.append({**slots[slot + 1], "method": v1.CHARGE, "status": "Declined", "request": request})
            sources[slots[slot + 1]["id"]] = ["synthetic_decline"]
            store["trace"][request] = [event(slot, healthy[3], session=session)]

        activity.extend([event(0, healthy[0]), event(1, healthy[1]), event(2, healthy[2])])
        # A rejected payment can precede a successful retry with the same cart.
        if rng.choice((False, True)):
            decline(3)
        before = event(5, flow[3], session=session)
        payment = event(6, flow[4], request=order)
        ledger.append(payment)
        trace = store["trace"][order] = [before]
        control = {"id": v1._token(rng), "capture": "sampled" if plan.trace_gap else "complete"}
        store["capture"][order] = [control]
        original = next((e for e in flow if e["method"] == v1.EMPTY), None)
        if original and not plan.trace_gap:
            clear = event(7, original)
            trace.append(clear)
            # The fixture logs the request argument (overlay/fixture.go: EmptyCart), not a write receipt.
            mapping = {"id": key_id, "session": other if original["session"] != 1 else session}
            store["key"][clear["id"]] = [mapping]
            control = mapping
            if original["status"] != "OK":
                # A successful retry alone says nothing about which cart was targeted.
                control = {"id": retry_id, "session": mapping["session"], "attempts": []}
                if plan.retry not in ("none", "late"):
                    retry = {"error": original, "ack": flows["B04"][5]}.get(plan.retry, healthy[5])
                    control["attempts"].append(event(8, retry))
                store["retries"][clear["id"]] = [control]
        read = {"ok": healthy[-1], "ack": flows["B04"][-1]}.get(plan.retry, flow[-1])
        activity.append(event(9, read))
        if plan.readd:
            activity.append(event(10, healthy[1]))
            read = healthy[2]
        if read["lines"]:
            for n in range(declines):
                decline(12 + n * 2)
        if index != target:
            activity.append(event(16, read))
            continue
        # Draw the report delay from the *last attempt*, independent of its status. Slots
        # 7..15 consume at most 18 ticks after payment; use the remaining time for refreshes.
        last = ledger[-1]["tick"]
        as_of = last + rng.randint(20, 65)
        slots[16]["tick"] = rng.randint(last + 19, as_of - 1)
        slots[17]["tick"] = rng.randint(slots[16]["tick"] + 1, as_of)
        activity.append(event(16, read))
        if rng.choice((False, True)):
            activity.append(event(17, read))
        # A short client history can still show an empty cart, or an independently
        # verifiable missing RPC. Retention alone must not signal abstention.
        early = rng.randint(1, payment["tick"])
        recent = rng.randint(slots[10]["tick"] + 1, slots[16]["tick"])
        short_control = rng.choice((False, True)) and (not read["lines"] or len(trace) == 1)
        start = recent if plan.window_gap or short_control else early
        slots[19]["tick"] = as_of + rng.randint(1, 20)
        if plan.retry == "late":
            after_cutoff.append(event(19, healthy[5]))
        obj, mechanism = diagnosis(plan)
        refs = {payment["id"], ledger[-1]["id"], activity[-1]["id"], control["id"]}
        refs.update(e["id"] for e in trace)
        if plan.readd and not plan.window_gap:
            refs.update(slots[n]["id"] for n in (9, 10))
        truth = {"design": asdict(plan), "paid": order, "latest": ledger[-1]["request"],
                 "mechanism": mechanism, "object": obj, "sources": sources, "after_cutoff": after_cutoff}
    history = {"id": v1._token(rng), "since": start,
               "events": [e for e in activity if e["tick"] >= start]}
    store["activity"][session] = [history]
    truth["events"] = sorted(refs | {history["id"]})
    ticket = {"version": VERSION, "prompt_revision": PROMPT_REVISION, "session": session, "as_of": as_of, "prompt": PROMPT,
              "query_limit": LIMIT, "tools": METHODS, "query": {"op": "<tool>", "value": "<exact id>"},
              "submit": {"op": "submit", "paid": "<request>", "latest": "<request>",
                         "object": v1.OBJECTS, "mechanism": sorted({diagnosis(c)[1] for c in CASES}), "events": ["<id>"]}}
    truth["digest"] = _digest([ticket, store])
    return ticket, store, truth


def build(source: Path, out: Path, seed: int):
    flows = v1._sources(source)
    rng = random.Random(seed)
    cases = list(CASES)
    rng.shuffle(cases)
    out.mkdir(parents=True, exist_ok=False)
    for folder in ("private", "tasks", "store"):
        (out / folder).mkdir(mode=0o700)
    answers = {}
    for case in cases:
        name = v1._token(rng)
        ticket, store, answers[name] = _scene(rng, flows, case)
        (out / "tasks" / name).mkdir()
        (out / "tasks" / name / "task.json").write_bytes(v1._encode(ticket))
        (out / "store" / f"{name}.json").write_bytes(v1._encode(store))
    data = {"version": VERSION, "prompt_revision": PROMPT_REVISION, "revision": v1.REVISION,
            "seed": seed, "source_hash": _digest(flows), "answers": answers}
    (out / "private" / "answers.json").write_bytes(v1._encode(data))
    return len(answers)


def query(store, req):
    if (not isinstance(req, dict) or set(req) != {"op", "value"} or not isinstance(req["op"], str)
            or req["op"] not in METHODS or not isinstance(req["value"], str) or not v1.ID.fullmatch(req["value"])):
        return {"error": "invalid_query"}
    return {"matches": store[req["op"]].get(req["value"], [])}


def play(batch: Path, name: str, attempts: Path, incoming, outgoing):
    task, store = v1._load_scene(batch, name)
    if task.get("version") != VERSION:
        raise ValueError("wrong challenge version")
    attempts.mkdir(parents=True, exist_ok=True)
    with (attempts / f"{name}.jsonl").open("xb") as log:
        def emit(reply):
            outgoing.write(v1._encode(reply).decode())
            outgoing.flush()

        emit(task)
        for i in range(LIMIT + 1):
            line = incoming.readline(8193)
            if not line or len(line) > 8192:
                return
            try:
                req = json.loads(line)
                v1._encode(req)
            except (RecursionError, ValueError):
                req = None
            final = isinstance(req, dict) and req.get("op") == "submit"
            if not final and i == LIMIT:
                emit({"error": "query_limit"})
                return
            reply = {"received": True} if final else query(store, req)
            log.write(v1._encode({"request": req, "reply": reply}))
            log.flush()
            emit(reply)
            if final:
                return


def _grade(rows, store, key):
    fields = ("valid", "paid", "latest", "object", "mechanism", "evidence", "joint", "overclaim", "false_alarm")
    result = {**dict.fromkeys(fields, False), "queries": 0}
    if not rows or len(rows) > LIMIT + 1:
        return result
    observed = set()
    for i, row in enumerate(rows):
        if not isinstance(row, dict) or set(row) != {"request", "reply"}:
            return result
        req = row["request"]
        if isinstance(req, dict) and req.get("op") == "submit":
            if i != len(rows) - 1 or v1._encode(row["reply"]) != v1._encode({"received": True}):
                return result
            break
        response = query(store, req)
        if v1._encode(response) != v1._encode(row["reply"]):
            return result
        result["queries"] += 1
        for item in response.get("matches", []):
            observed.add(item["id"])
            observed.update(e["id"] for e in item.get("events", []))
    else:
        return result
    if (set(req) != {"op", "paid", "latest", "object", "mechanism", "events"}
            or req["object"] not in v1.OBJECTS or req["mechanism"] not in [diagnosis(c)[1] for c in CASES]
            or not isinstance(req["events"], list) or len(req["events"]) > 9
            or not all(isinstance(x, str) and v1.ID.fullmatch(x) for x in [req["paid"], req["latest"], *req["events"]])
            or len(set(req["events"])) != len(req["events"])):
        return result
    result["valid"] = True
    for field in ("paid", "latest", "object", "mechanism"):
        result[field] = req[field] == key[field]
    result["evidence"] = set(req["events"]) == set(key["events"]) and set(req["events"]) <= observed
    result["joint"] = all(result[k] for k in ("paid", "latest", "object", "mechanism", "evidence"))
    result["overclaim"] = key["mechanism"] == UNKNOWN and not (result["object"] and result["mechanism"])
    result["false_alarm"] = (key["mechanism"] in NORMAL
                             and (req["object"] is not None or req["mechanism"] not in NORMAL | {UNKNOWN}))
    return result


def score(batch: Path, attempts: Path):
    private = v1._read(batch / "private" / "answers.json")
    keys = private["answers"]
    if (private["version"] != VERSION or private["revision"] != v1.REVISION
            or Counter(Case(**v["design"]) for v in keys.values()) != Counter(CASES)):
        raise ValueError("not a complete timeline suite")
    allowed = {f"{name}.jsonl" for name in keys}
    if any(p.name not in allowed for p in attempts.iterdir()):
        raise ValueError("unexpected attempt file")
    results = {}
    for name, key in keys.items():
        ticket, store = v1._load_scene(batch, name)
        if ticket.get("prompt_revision", 1) != private.get("prompt_revision", 1) or key["digest"] != _digest([ticket, store]):
            raise ValueError("question or store has changed")
        path = attempts / f"{name}.jsonl"
        rows = []
        if not path.is_symlink() and path.is_file() and path.stat().st_size <= 512_000:
            try:
                rows = [json.loads(line) for line in path.read_bytes().splitlines()]
                v1._encode(rows)
            except (RecursionError, ValueError):
                rows = []
        results[name] = {**_grade(rows, store, key), "missing": not path.exists()}
    totals = {k: sum(r[k] for r in results.values()) for k in next(iter(results.values()))}
    if "prompt_revision" in private:
        totals["prompt_revision"] = private["prompt_revision"]
    return {"version": VERSION, "total": len(keys), **totals, "results": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("build")
    g.add_argument("source", type=Path)
    g.add_argument("--out", type=Path, required=True)
    g.add_argument("--seed", type=int, required=True)
    p = sub.add_parser("play")
    p.add_argument("task_id")
    s = sub.add_parser("score")
    s.add_argument("--out", type=Path, required=True)
    for group in (p, s):
        group.add_argument("--batch", type=Path, required=True)
        group.add_argument("--attempts", type=Path, required=True)
    args = parser.parse_args()
    if args.cmd == "build":
        print(f"Prepared {build(args.source, args.out, args.seed)} timeline challenges.")
    elif args.cmd == "play":
        sys.stdin.reconfigure(encoding="utf-8")
        sys.stdout.reconfigure(encoding="utf-8")
        play(args.batch, args.task_id, args.attempts, sys.stdin, sys.stdout)
    else:
        results = score(args.batch, args.attempts)
        with args.out.open("xb") as f:
            f.write(v1._encode(results))
        print(json.dumps({k: v for k, v in results.items() if k != "results"}))


if __name__ == "__main__":
    main()
