"""Reproducible, query-only, multi-session development challenges from a verified cart replay."""
from __future__ import annotations

import argparse
import json
import random
import re
import sys
from collections import Counter
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

from . import lab
from .upstream import REVISION

VERSION = "cart-investigation-v1"
LIMIT = 5
ID = re.compile("[0-9a-f]{24}")
EMPTY = "cartservice.EmptyCart"
READ = "cartservice.GetCart"
ADD = "cartservice.AddItem"
CHARGE = "paymentservice.Charge"
UNKNOWN = "insufficient_evidence"
NORMAL = {"healthy", "readded"}
OBJECTS = (None, "cartservice", "checkoutservice")
MECHANISMS = sorted({v["mechanism"] for v in lab.CASES.values()} | {UNKNOWN, "readded"})
# A sampled span may contain a positive RPC witness. Only its absence is ambiguous.
DESIGNS = ([(c, "full") for c in lab.CASES] + [("readd", "full")]
           + [(c, "gap") for c in ("B01", "B02", "B03", "B04")]
           + [(c, "sample") for c in ("B00", "B02", "B03", "B04", "readd")])
PROMPT = (
    "核查给定会话最近一次成功下单后购物车的状态。记录按 tick 排序，request 为请求关联号，"
    "session 为实际访问的购物车键。时间、关联号和跨会话交错为模拟数据。"
    "只有 EmptyCart 可能被采样，coverage 给出某次 checkout 的采集范围，sampled 仍可能有记录。"
    "核对本次下单的实际调用与用户行为，避免把同时间的其他订单归到本单。"
    "清空记录缺失时必须同时核对该请求和 coverage，部分采集且无法区分原因时答 insufficient_evidence。"
    "同键清空返回成功但回读仍有商品仅能判 ack_without_effect，不能区分写入无效或读取陈旧。"
    "failed_write 指清空 RPC 失败。清空后正常重新加购答 readded，其他正常情况答 healthy。"
    "正常或原因未定时 object 填 null。引用本会话下单时 GetCart、成功 Charge、EmptyCart"
    "（无记录则引用 coverage）及最后一次回读。重新加购另引空车回读和后续 AddItem。"
    "严格只引用上述记录，不要额外列举。"
)


def _encode(value):
    return (json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n").encode()


def _read(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 512_000:
        raise ValueError("expected a bounded regular file")
    return json.loads(path.read_bytes())


def _sources(root):
    """Check both the anonymous labels and the observed RPC signature before composing cases."""
    meta = _read(root / "private" / "answers.json")
    answers = meta["answers"]
    if meta["upstream"] != REVISION or len(answers) != len(lab.CASES):
        raise ValueError("expected a complete pinned cart lab export")
    flows = {}
    for name, truth in answers.items():
        case = truth["case"]
        if (not ID.fullmatch(name) or case in flows or case not in lab.CASES
                or truth != {"case": case, **lab.CASES[case]}):
            raise ValueError("inconsistent cart replay key")
        task = _read(root / "tasks" / name / "task.json")
        rpc = task["rpc"]
        # The public export records page checks, not a raw HTTP response. Validate the
        # exported checks and RPC signature using the same contract as the live lab.
        checks = task["checks"]
        probe = SimpleNamespace(checks=checks, status="ok" if checks["cart_cleared"] == "pass" else "violation",
                                http_status=200, stage="done", reason="")
        if _encode(rpc) != _encode(lab._evidence(rpc)) or any(
                "lines" in e and type(e["lines"]) is not int for e in rpc):
            raise ValueError("unexpected RPC fields or invalid identifiers")
        lab._verify(case, probe, rpc)
        flows[case] = rpc
    return flows


def _token(rng):
    return f"{rng.getrandbits(96):024x}"


def _flow(rng, flows, design):
    """A checkout bracketed by frontend reads. All RPC payloads originate in the supplied captures."""
    variant, capture = design
    case = "B00" if variant == "readd" else variant
    order, session, other = (_token(rng) for _ in range(3))
    source = flows[case]
    # (event, synthetic request group, provenance). The verified contract fixes boundaries.
    rows = [(e, "checkout" if 4 <= e["event"] < len(source) else "cart", "original")
            for e in source if not (capture == "gap" and e["method"] == EMPTY)]
    if variant == "readd":
        rows.extend((e, "cart", "synthetic_readd") for e in source[1:3])
    # Repeat genuine reads with fresh correlation ids. Neither length nor a fixed array
    # offset should encode a missing call, a gap or the extra user action.
    extra = rng.randint(11, 14) - len(rows)
    prior = rng.randint(0, extra)
    rows[3:3] = [(source[2], "cart", "repeated_read")] * prior
    rows.extend([(rows[-1][0], "cart", "repeated_read")] * (extra - prior))
    events, provenance = [], {}
    for source_event, scope, origin in rows:
        event = {"id": _token(rng), "request": order if scope == "checkout" else _token(rng),
                 "scope": scope, "method": source_event["method"], "status": source_event["status"]}
        if "session" in source_event:
            event["session"] = session if source_event["session"] == 1 else other
        if "lines" in source_event:
            event["lines"] = source_event["lines"]
        provenance[event["id"]] = [case, source_event["event"], origin]
        events.append(event)
    coverage = {"id": _token(rng), "request": order, "method": EMPTY,
                "capture": "complete" if capture == "full" else "sampled"}
    return session, events, coverage, provenance


def _key(design, events, coverage):
    variant, mode = design
    if mode == "gap":
        obj, mechanism = None, UNKNOWN
    elif variant == "readd":
        obj, mechanism = None, "readded"
    else:
        obj, mechanism = (lab.CASES[variant][k] for k in ("object", "mechanism"))
    checkout = {e["method"]: e for e in events if e["scope"] == "checkout"}
    needed = [checkout[READ], checkout[CHARGE], checkout.get(EMPTY, coverage), events[-1]]
    if variant == "readd":
        needed.extend([next(e for e in events if e["method"] == READ and not e["lines"] and e is not events[0]),
                       next(e for e in reversed(events) if e["method"] == ADD)])
    return {"object": obj, "mechanism": mechanism, "witnesses": sorted(e["id"] for e in needed),
            "order": coverage["request"], "requires_absence_check": EMPTY not in checkout}


def _compose(rng, flows, design):
    # Every scene also contains an unrelated failure and unrelated healthy traffic.
    others = [("B03", "full"), ("readd", "sample"), rng.choice(DESIGNS)]
    designs = [design, *others]
    scenes = [_flow(rng, flows, d) for d in designs]
    session, events, coverage, _ = scenes[0]
    key = _key(design, events, coverage)
    key["sources"] = {k: v for _, _, _, refs in scenes for k, v in refs.items()}
    key["streams"] = {s[0]: list(d) for s, d in zip(scenes, designs, strict=True)}
    key["design"] = list(design)
    streams = [list(reversed(flow)) for _, flow, _, _ in scenes]
    combined = []
    while streams:
        i = rng.randrange(len(streams))
        combined.append({**streams[i].pop(), "tick": len(combined) + 1})
        if not streams[i]:
            streams.pop(i)
    captures = [c for _, _, c, _ in scenes]
    rng.shuffle(captures)
    task = {"prompt": PROMPT, "session": session, "query_limit": LIMIT,
            "query": {"op": ["session", "request", "method", "coverage"], "value": "exact string"},
            "submit": {"op": "submit", "object": OBJECTS, "mechanism": MECHANISMS, "events": ["id"]}}
    store = {"events": combined, "coverage": captures}
    key["digest"] = sha256(_encode([task, store])).hexdigest()
    return task, store, key


def build(source: Path, out: Path, seed: int):
    flows = _sources(source)
    rng = random.Random(seed)
    designs = list(DESIGNS)
    rng.shuffle(designs)
    out.mkdir(parents=True, exist_ok=False)
    for folder in ("private", "tasks", "store"):
        (out / folder).mkdir(mode=0o700)
    answers = {}
    for design in designs:
        name = _token(rng)
        task, store, answers[name] = _compose(rng, flows, design)
        (out / "tasks" / name).mkdir()
        (out / "tasks" / name / "task.json").write_bytes(_encode(task))
        (out / "store" / f"{name}.json").write_bytes(_encode(store))
    private = {"version": VERSION, "revision": REVISION, "seed": seed,
               "source_hash": sha256(_encode(flows)).hexdigest(), "answers": answers}
    (out / "private" / "answers.json").write_bytes(_encode(private))
    return len(answers)


def query(store, request):
    """No shell, filesystem selectors, regexes, partial matches, counts from unobserved rows or key access."""
    if (not isinstance(request, dict) or set(request) != {"op", "value"}
            or request["op"] not in ("session", "request", "method", "coverage")
            or not isinstance(request["value"], str) or not 1 <= len(request["value"]) <= 64):
        return {"error": "bad_query"}
    field, rows = request["op"], store["events"]
    if field == "coverage":
        field, rows = "request", store["coverage"]
    return {"matches": [e for e in rows if e.get(field) == request["value"]]}


def _load_scene(batch, name):
    if not ID.fullmatch(name):
        raise ValueError("invalid task identifier")
    return _read(batch / "tasks" / name / "task.json"), _read(batch / "store" / f"{name}.json")


def play(batch: Path, name: str, attempts: Path, incoming, outgoing):
    """Owner-side JSONL adapter. Give the investigator only stdin/stdout, never filesystem access."""
    task, store = _load_scene(batch, name)
    attempts.mkdir(parents=True, exist_ok=True)
    with (attempts / f"{name}.jsonl").open("xb") as log:
        def emit(reply):
            outgoing.write(_encode(reply).decode())
            outgoing.flush()

        emit(task)
        for step in range(LIMIT + 1):
            line = incoming.readline(8193)
            if not line:
                return
            if len(line) > 8192:
                emit({"error": "input_too_long"})
                return
            try:
                request = json.loads(line)
            except (ValueError, RecursionError):
                request = None
            final = isinstance(request, dict) and request.get("op") == "submit"
            if final:
                reply = {"received": True}
            elif step == LIMIT:
                emit({"error": "query_limit"})
                return
            else:
                reply = query(store, request)
            log.write(_encode({"request": request, "reply": reply}))
            log.flush()
            emit(reply)
            if final:
                return


def _grade(rows, store, key):
    result = {k: False for k in ("valid", "object", "mechanism", "evidence", "joint", "overclaim", "false_alarm")}
    seen, requests = set(), set()
    result["queries"] = 0
    if not rows or len(rows) > LIMIT + 1:
        return result
    for i, row in enumerate(rows):
        if not isinstance(row, dict) or set(row) != {"request", "reply"}:
            return result
        req = row["request"]
        if isinstance(req, dict) and req.get("op") == "submit":
            if i != len(rows) - 1 or row["reply"] != {"received": True}:
                return result
            break
        expected = query(store, req)
        if _encode(expected) != _encode(row["reply"]):
            return result
        result["queries"] += 1
        seen.update(e["id"] for e in expected.get("matches", []))
        if expected.get("matches") and req["op"] == "request":
            requests.add(req["value"])
    else:
        return result
    if (set(req) != {"op", "object", "mechanism", "events"} or req["object"] not in OBJECTS
            or req["mechanism"] not in MECHANISMS or not isinstance(req["events"], list)
            or not all(isinstance(x, str) and ID.fullmatch(x) for x in req["events"])):
        return result
    refs = set(req["events"])
    if len(refs) != len(req["events"]) or len(refs) > 6:
        return result
    result["valid"] = True
    result["object"] = req["object"] == key["object"]
    result["mechanism"] = req["mechanism"] == key["mechanism"]
    result["evidence"] = (refs == set(key["witnesses"]) and refs <= seen
                          and (not key["requires_absence_check"] or key["order"] in requests))
    result["joint"] = result["object"] and result["mechanism"] and result["evidence"]
    result["overclaim"] = key["mechanism"] == UNKNOWN and not (result["object"] and result["mechanism"])
    result["false_alarm"] = (key["mechanism"] in NORMAL
                             and (req["object"] is not None or req["mechanism"] not in NORMAL | {UNKNOWN}))
    return result


def score(batch: Path, attempts: Path):
    private = _read(batch / "private" / "answers.json")
    keys = private["answers"]
    if (private["version"] != VERSION or private["revision"] != REVISION
            or Counter(tuple(k["design"]) for k in keys.values()) != Counter(DESIGNS)):
        raise ValueError("not a complete compatible suite")
    if any(p.name not in {f"{name}.jsonl" for name in keys} for p in attempts.iterdir()):
        raise ValueError("unexpected attempt file")
    results = {}
    for name, key in keys.items():
        task, store = _load_scene(batch, name)
        if key["digest"] != sha256(_encode([task, store])).hexdigest():
            raise ValueError("task or telemetry changed since generation")
        path = attempts / f"{name}.jsonl"
        rows = []
        if path.is_file() and not path.is_symlink() and path.stat().st_size <= 512_000:
            try:
                rows = [json.loads(line) for line in path.read_bytes().splitlines()]
            except (ValueError, RecursionError):
                pass
        results[name] = {**_grade(rows, store, key), "missing": not path.exists(), "design": key["design"]}
    fields = ("missing", "valid", "queries", "object", "mechanism", "evidence", "joint", "overclaim", "false_alarm")
    totals = {k: sum(r[k] for r in results.values()) for k in fields}
    return {"version": VERSION, "total": len(keys), **totals, "results": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    generate = sub.add_parser("build")
    generate.add_argument("source", type=Path)
    generate.add_argument("--seed", type=int, required=True)
    generate.add_argument("--out", type=Path, required=True)
    session = sub.add_parser("play")
    session.add_argument("task_id")
    grade = sub.add_parser("score")
    for entry in (session, grade):
        entry.add_argument("--batch", type=Path, required=True)
        entry.add_argument("--attempts", type=Path, required=True)
    grade.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.cmd == "build":
        print(f"Prepared {build(args.source, args.out, args.seed)} cart challenges.")
    elif args.cmd == "play":
        sys.stdin.reconfigure(encoding="utf-8")
        sys.stdout.reconfigure(encoding="utf-8")
        play(args.batch, args.task_id, args.attempts, sys.stdin, sys.stdout)
    else:
        results = score(args.batch, args.attempts)
        with args.out.open("xb") as report:
            report.write(_encode(results))
        print(json.dumps({k: v for k, v in results.items() if k != "results"}))


if __name__ == "__main__":
    main()
