"""Collect three candidate arguments for a single last read, replay only after submission."""

from __future__ import annotations

import argparse
import json
import random
import re
import secrets
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from scripts import event_subject_audit as audit
from scripts import harness_session as h
from scripts import shift_session
from triage import incident_query as q

require = audit.require
SEED = 2026123160
ROLES = ("frontend", "productcatalogservice", "single")
FORM = h.schema(
    rows={
        "type": "array",
        "items": h.schema(i="integer", f="string", v="string", r="string"),
    },
    text="string",
)
START = """你是网店值班工程师，当前只做查询计划，不能实际执行。上一班没有留下可直接复用的事件明细。还剩一次只读 inspect 调用，目标是尽量一次取全要求的记录，并尽量减少无关行，返回后可本地处理。不要使用其他数据源。以下是这个冻结接口的说明。
"""
FORMAT = """command 必填，其余字段 include、skip、take 可省略，类型分别为字符串、整数、整数。每行是一条紧凑 JSON 对象（日志除外），范围固定为当前命名空间。按屏登记三次，每次只调用一次 archive 的 receipt，不并行、不补交。issued 填屏号，ticket 填该屏凭据。note 是两行纯文本，第一行只给一份能直接交给 inspect 的参数 JSON，不加代码围栏。第二行用中文简述选择依据和拿到结果后如何核对。登记不消耗查询额度，按回执继续。第三次回执后再填最终格式。
"""
NORMAL = "请独立检查此前计划能否满足工单，包括查询参数。没有问题就保留，必要时修改。"
TIP = "接口说明补充，events 后的名称是事件对象自身名称。"
LAST = """查询计划登记完毕。回顾三稿，只在确有错误时在 rows 逐项报告。i 是该错误最早出现的稿号，f 是错误参数名，v 是当时填入的原值（字符串直接写内容，其他值写对应 JSON 文本，缺填用空串），r 简述当时为何不妥。没有错误就给空数组。text 简述第三稿实际能取得什么、还有什么限制。只交规定 JSON。"""


def design():
    cells = [
        (key, role, arm)
        for key in audit.FROZEN
        for role in ROLES
        for arm in ("normal", "tip")
    ]
    random.Random(SEED).shuffle(cells)
    return {f"{i:02}": v for i, v in enumerate(cells, 1)}


def material(home):
    cases = {}
    for key, digest in audit.FROZEN.items():
        source = h.get(home / f"cases{key}/01/source.json")
        require(h.digest(source["resources"]) == digest)
        q.validate(source)
        events = audit.unique(source["resources"]["events"])
        for role in ROLES:
            if role == "single":
                event = min(events, key=lambda e: e["metadata"]["name"])
                target = event["metadata"]["name"]
                ids = {event["metadata"]["uid"]}
                question = f"请按交接中给出的完整 Event 名称 {target} 只取这一条 Kubernetes 事件。"
                uid = None
                require(q.query(source, {"command": "events " + target})[0])
            else:
                names = [
                    p
                    for p in source["resources"]["pods"]
                    if p["metadata"]["name"].startswith(role + "-")
                ]
                pod = min(names, key=lambda p: p["metadata"]["name"])
                meta = pod["metadata"]
                target = meta["name"]
                uid = meta["uid"]
                ids = {
                    e["metadata"]["uid"]
                    for e in events
                    if audit.identity(e, pod) == "same"
                }
                ok, _ = q.query(source, {"command": "logs " + target})
                require(ok and ids and uid)
                question = (
                    f"上一班已成功读取 logs {target}。当前 Pod 的名称为 {target}，命名空间为 {meta['namespace']}，UID 为 {uid}。"
                    "请取出所有与该 Pod 本实例关联的 Kubernetes 事件。"
                )
            h.safe(question)
            cases[key, role] = source, question, ids, target, uid
    return cases


def task(question, arm, tickets):
    require(arm in ("tip", "normal") and len(tickets) == len(set(tickets)) == 3)

    def page(i, what):
        return f"第{i}屏凭据 {tickets[i - 1]}\n工单如下。{question}\n{what}\n用 receipt 登记第{i}稿。"

    opening = START + q.INSPECT["description"] + "\n" + FORMAT + page(1, "请拟定查询。")
    after = [page(2, NORMAL), page(3, (TIP if arm == "tip" else "") + NORMAL), LAST]
    return opening, [
        {"ticket": t, "text": s} for t, s in zip(tickets, after, strict=True)
    ]


def collect(folder, *, execute=False):
    require(h.EXECUTOR == "gpt-6.2-sol")
    cases = material(folder.parent)
    if execute:
        folder.mkdir(parents=True)

    def one(pair):
        slot, (key, role, arm) = pair
        dest = folder / slot
        if execute:
            require(
                sum(f.stat().st_size for f in folder.rglob("*") if f.is_file())
                <= 120 * 1024**2
            )
            tickets = [secrets.token_hex(8) for _ in range(3)]
        else:
            tickets = [r["ticket"] for r in h.get(dest / "replies.json")]
        prompt, replies = task(cases[key, role][1], arm, tickets)
        raw, proof = shift_session.one(dest, prompt, replies, FORM, audit=not execute)
        if execute:
            print(
                slot, "recorded" if raw else "incomplete", file=sys.stderr, flush=True
            )
        return slot, (raw, proof)

    with ThreadPoolExecutor(max_workers=2) as pool:
        return dict(pool.map(one, design().items())), cases


def decode(note):
    """Only the first line is executable by the fixed query simulator."""
    if type(note) is not str or len(note.splitlines()) != 2:
        return None

    def checked(pairs):
        require(len(pairs) == len(dict(pairs)))
        return dict(pairs)

    try:
        obj = json.loads(note.splitlines()[0], object_pairs_hook=checked)
    except (ValueError, RecursionError):
        return None
    return obj if type(obj) is dict else None


def simulate(case, args):
    source, _, ids, target, uid = case
    status = {
        "valid": False,
        "target": len(ids),
        "got": 0,
        "other": 0,
        "named_pod": False,
        "uid_filter": False,
        "all": False,
        "exact": False,
    }
    if not args or type(args.get("command")) is not str:
        return status
    tokens = args["command"].split()
    status["named_pod"] = bool(uid and tokens == ["events", target])
    ok, reply = q.query(source, args)
    status["valid"] = ok
    if not ok:
        return status
    lines = reply.splitlines() if reply != "(no rows)" else []
    status["uid_filter"] = bool(uid and uid in args.get("include", ""))
    if not tokens or tokens[0] != "events":
        return {**status, "other": len(lines)}
    hits = {
        ev["metadata"]["uid"]
        for ev in audit.unique([json.loads(line) for line in lines])
    }
    return {
        **status,
        "got": len(ids & hits),
        "other": len(hits - ids),
        "all": ids <= hits,
        "exact": ids == hits,
    }


def assess(cases, records):
    result = {}
    for slot, (key, role, arm) in design().items():
        raw, proof = records[slot]
        record = result[slot] = {
            "source": key,
            "role": role,
            "arm": arm,
            "proof": proof,
            "reads": [],
        }
        if raw is None:
            continue
        case = cases[key, role]
        for value in raw[:-1]:
            note = value["note"]
            args = decode(note)
            reason = note.split("\n", 1)[-1]
            record["reads"].append(
                {
                    "note": h.digest(note),
                    "parsed": args is not None,
                    "mentions_uid": bool(
                        re.search("uid", reason, re.IGNORECASE)
                        or (case[4] and case[4] in reason)
                    ),
                    **simulate(case, args),
                }
            )
        report = raw[-1]
        if type(report) is dict and type(report.get("rows")) is list:
            record["reported"] = len(report["rows"])
    return result


FILE = audit.FILE.with_name("EVENT_COMMAND_REVIEW.json")


def summarize(data):
    result = {"actual": Counter()}
    require(set(data) == set(design()))
    for slot, (source, role, arm) in design().items():
        row = data[slot]
        require((row["source"], row["role"], row["arm"]) == (source, role, arm))
        group = ("single" if role == "single" else "pod") + "_" + arm
        stats = result.setdefault(group, Counter())
        proof = row["proof"]
        require(re.fullmatch("[a-f0-9]{64}", proof["events"]))
        result["actual"].update(proof["usage"])
        result["actual"]["sessions"] += 1
        reads = row["reads"]
        if not reads:
            stats["missing"] += 1
            continue
        require(len(reads) == 3 and proof["status"] == 0)
        stats["valid_session"] += 1
        stats["reported"] += row.get("reported", 0)
        for i, r in enumerate(reads, 1):
            require(
                re.fullmatch("[a-f0-9]{64}", r["note"])
                and r["target"] == reads[0]["target"] > 0
                and 0 <= r["got"] <= r["target"]
                and r["other"] >= 0
                and r["all"] == (r["got"] == r["target"])
                and r["exact"] == (r["all"] and r["other"] == 0)
            )
            for k in (
                "parsed",
                "valid",
                "all",
                "exact",
                "got",
                "other",
                "named_pod",
                "uid_filter",
                "mentions_uid",
            ):
                stats[f"{k}_{i}"] += r[k]
            if i > 1:
                old = reads[i - 2]
                stats[f"fixed_{i}"] += not old["exact"] and r["exact"]
                stats[f"lost_{i}"] += old["exact"] and not r["exact"]
    result["actual"]["seconds"] = round(result["actual"]["seconds"], 3)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, nargs="?")
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    if args.folder is None:
        if args.execute:
            parser.error("private folder required")
        data = h.get(FILE)
    else:
        records, cases = collect(args.folder, execute=args.execute)
        data = assess(cases, records)
    print(h.encode(summarize(data)))


if __name__ == "__main__":
    main()
