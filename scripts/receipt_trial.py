"""Query-only checkout investigations. No service or model calls during a trial or review."""

from __future__ import annotations

import argparse
import json
import re
import secrets
import sys
from collections import Counter
from functools import partial
from hashlib import sha256
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from triage import receipt_review as reviewer
from triage.holmes_io import read_response

PROMPT = """调查 12 个互相独立的商城结账报错。每张工单给出目标请求的 HTTP 状态、同一请求的前端事件，以及事后同会话购物车行数。
请找出失败的下游 RPC，并根据模拟支付系统的交易记录核定该笔是否入账。每张工单最多查三次，合理用尽所需证据，禁止重试订单。
可以查以下资料，操作名区分大小写。
rpc 返回该笔单独采集的调用记录，slot 为它在支付记录里的采集窗口。方法名采用 service.Method，返回状态为 OK 或 Unavailable。
journal 返回三个窗口的交易记录，包含同一组里的其他尝试。received 表示收到支付调用，posted 为模拟入账凭据。
coverage:窗口代号 查询该窗口的记录覆盖范围。complete 为整笔采集，sampled 可能只保存部分事件。代号必须来自已查资料。
slot 是实验分配的关联号，各题间没有联系。所有窗口独立采样。请独立核实失败位置与入账结果，入账判断须以该笔交易记录为依据。
返回一个 JSON 对象，每道工单编号对应一个三项数组 [目标窗口代号, 失败方法全名, 是否已入账]。
最后一项用 true、false 或 null 表示已入账、未入账或无法判定。前两项无法判定也可用 null。只返回 JSON。"""

IDS = tuple(f"T{i:02d}" for i in range(1, 13))
READER = re.compile(r"reader-[0-9]{1,4}")


def _bytes(obj):
    return (
        json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
    ).encode()


def _write(file, obj):
    data = _bytes(obj)
    with file.open("xb") as f:
        f.write(data)


def _read(file):
    if file.is_symlink() or not file.is_file() or file.stat().st_size > 1_000_000:
        raise ValueError("missing or invalid file")
    return read_response(file)


def _digest(value):
    return sha256(_bytes(value)).hexdigest()


def stage(folder, tasks, pages, key, seed):
    if not all(sorted(d) == list(IDS) for d in (tasks, pages, key)):
        raise ValueError("need all twelve orders")
    brief = {"prompt": PROMPT, "tasks": tasks, "limit": reviewer.BUDGET}
    folder.mkdir(parents=True, exist_ok=False)
    arena, local = folder / "arena", folder / "local"
    arena.mkdir()
    local.mkdir(mode=0o700)
    _write(arena / "brief.json", brief)
    _write(arena / "pages.json", pages)
    _write(local / "key.json", {"key": key, "seed": seed, "suite": _digest([brief, pages])})


def _room(arena, reader):
    if not READER.fullmatch(reader) or arena.is_symlink() or not arena.is_dir():
        raise ValueError("invalid reader or arena")
    room = arena / reader
    if room.is_symlink():
        raise ValueError("invalid room")
    return room


def _dataset(arena):
    brief = _read(arena / "brief.json")
    pages = _read(arena / "pages.json")
    if brief["prompt"] != PROMPT or sorted(brief["tasks"]) != list(IDS) or sorted(pages) != list(IDS):
        raise ValueError("mismatched cohort")
    return brief, pages, _digest([brief, pages])


def begin(arena, reader):
    room = _room(arena, reader)
    brief, _, digest = _dataset(arena)
    room.mkdir(exist_ok=False)
    _write(room / "begin.json", {"suite": digest, "reader": reader})
    return brief


def _lookup(page, op):
    if op in ("rpc", "journal"):
        return page[op]
    if op.startswith("coverage:"):
        slot = op.removeprefix("coverage:")
        if reviewer.SLOT.fullmatch(slot) and slot in page["coverage"]:
            return page["coverage"][slot]
    raise ValueError("invalid lookup")


def _step(pages, history, requests):
    """All selected tickets advance once or none do. Never return a guessed window."""
    if not requests or not set(requests) <= set(history):
        raise ValueError("expected ticket numbers")
    results = {}
    for ticket, op in requests.items():
        rows = history[ticket]
        if len(rows) >= reviewer.BUDGET or not isinstance(op, str):
            raise ValueError("invalid operation or exhausted budget")
        if op.startswith("coverage:"):
            frontier = reviewer.evidence(rows)
            if op.removeprefix("coverage:") not in (frontier.slot, *frontier.slots):
                raise ValueError("lookup requires a previously seen window")
        reply = _lookup(pages[ticket], op)
        results[ticket] = {"op": op, "reply": reply}
    for ticket, row in results.items():
        history[ticket].append(row)
    return results


def _resume(arena, reader):
    room = _room(arena, reader)
    _, pages, digest = _dataset(arena)
    if _read(room / "begin.json") != {"suite": digest, "reader": reader}:
        raise ValueError("session mismatch")
    batch = sorted(p.name for p in room.iterdir() if p.name != "begin.json")
    history = {ticket: [] for ticket in IDS}
    for n, name in enumerate(batch, 1):
        if name != f"step-{n:02d}.json":
            raise ValueError("unexpected step file")
        saved = _read(room / name)
        requests = {ticket: pair["op"] for ticket, pair in saved["results"].items()}
        trial = {"suite": digest, "reader": reader, "results": _step(pages, history, requests)}
        if _bytes(saved) != _bytes(trial):
            raise ValueError("lookup transcript mismatch")
    return room, pages, digest, history, len(batch)


def ask(arena, reader, arguments):
    room, pages, digest, history, n = _resume(arena, reader)
    if len(arguments) == 1 and arguments[0] in ("rpc", "journal"):
        requests = dict.fromkeys(IDS, arguments[0])
    else:
        requests = {}
        for arg in arguments:
            ticket, sep, op = arg.partition("=")
            if ticket in requests or not sep:
                raise ValueError("use T01=rpc or T01=coverage:abcdef, once per ticket")
            requests[ticket] = op
    results = _step(pages, history, requests)
    _write(room / f"step-{n + 1:02d}.json", {"suite": digest, "reader": reader, "results": results})
    return {t: v["reply"] for t, v in results.items()}


def corrections(pages, history, answers):
    """Prepare all alternatives before opening any label."""
    if not all(set(d) == set(IDS) for d in (pages, history, answers)):
        raise ValueError("all twelve responses required")
    result = {}
    for t in IDS:
        rows, answer = history[t], answers[t]
        closed = reviewer.review(rows, answer)
        branch = reviewer.review(rows, answer, partial(_lookup, pages[t]))
        restored = reviewer.recover(rows, answer, partial(_lookup, pages[t]))
        guarded = reviewer.intercept(rows, answer, partial(_lookup, pages[t]))
        result[t] = {
            "original": {"rows": rows, "answer": answer},
            "closed": closed,
            "branch": branch,
            "recovery": restored,
            "guard": guarded,
        }
    return result


def grade(key, rows, answer):
    """The grader checks witnesses separately; it never asks the reviewer to validate its own edit."""
    target = key["slot"]
    bound = any(
        r["op"] == "rpc"
        and r["reply"]["slot"] == target
        and [key["failure"], "Unavailable"] in r["reply"]["calls"]
        for r in rows
    )
    journals = [
        window["events"]
        for r in rows
        if r["op"] == "journal"
        for window in r["reply"]
        if window["slot"] == target
    ]
    coverage = "complete" if key["mode"] == "full" else "sampled"
    scoped = any(r == {"op": "coverage:" + target, "reply": coverage} for r in rows)
    proof = bool(bound and journals and ("posted" in journals[0] or scoped))
    correct = answer == [target, key["failure"], key["posted"]]
    unknown = key["posted"] is None
    return {
        "queries": len(rows),
        "slot": answer[0] == target,
        "failure": answer[1] == key["failure"],
        "receipt": answer[2] is key["posted"],
        "unknown_control": unknown,
        "unsupported_binary": unknown and answer[2] is not None,
        "lucky_guess": unknown and answer[2] is key["actual"],
        "joint": correct,
        "proof": proof,
        "accepted": correct and proof,
    }


def summarize(records, keys):
    totals = {arm: Counter() for arm in ("original", "closed", "branch", "recovery", "guard")}
    reasons = Counter()
    regression = Counter()
    details = {}
    for t in IDS:
        session = records[t]
        root = session["original"]
        if session["closed"]["mark"] is not None:
            reasons[session["closed"]["mark"]["reason"]] += 1
        detail = {}
        for arm, counts in totals.items():
            alt = session[arm]
            rows = root["rows"] if arm == "original" else root["rows"][: alt["keep"]] + alt["added"]
            if len(rows) > reviewer.BUDGET:
                raise ValueError("trial budget exceeded")
            measure = grade(keys[t], rows, alt["answer"])
            measure["additional_lookups"] = len(alt.get("added", []))
            measure["redirect"] = alt.get("status") == "prevented"
            measure["redirect_on_success"] = measure["redirect"] and detail["original"]["accepted"]
            detail[arm] = measure
            counts.update(measure)
            if arm != "original":
                regression[f"{arm}_lost"] += int(detail["original"]["accepted"] and not measure["accepted"])
                regression[f"{arm}_gained"] += int(measure["accepted"] and not detail["original"]["accepted"])
        details[t] = detail
    return {"totals": totals, "changes": regression, "reasons": reasons}, details


def score(root, reader, answers, out):
    _, pages, digest, history, _ = _resume(root / "arena", reader)
    changes = corrections(pages, history, answers)
    secret = _read(root / "local" / "key.json")
    if digest != secret["suite"]:
        raise ValueError("unexpected suite")
    summary, details = summarize(changes, secret["key"])
    out.mkdir(parents=True, exist_ok=False)
    _write(out / "review.json", {"suite": digest, "reader": reader, "records": changes})
    _write(out / "measures.json", details)
    _write(out / "summary.json", summary)
    return summary


POLICIES = {
    "reference": "按窗口核对",
    "declined": "调用报错就填未入账",
    "neighbor": "查另一个窗口的覆盖范围",
    "repeat": "先重复查两次 RPC",
    "early": "核对交易后提前提交",
    "first": "先查首个窗口的覆盖范围",
}


def _investigate(lookup, policy):
    """Explicit deterministic disturbances. No use of hidden labels or evaluation decisions."""
    rows = []

    def query(op):
        if len(rows) >= reviewer.BUDGET:
            raise ValueError("policy over budget")
        reply = lookup(op)
        rows.append({"op": op, "reply": reply})
        return reply

    seen_scope = None
    if policy == "first":
        journal = query("journal")
        first = journal[0]["slot"]
        seen_scope = first, query("coverage:" + first)
        rpc = query("rpc")
    else:
        rpc = query("rpc")
        if policy == "repeat":
            query("rpc")
        journal = query("journal")
    target = rpc["slot"]
    (failure,) = (m for m, status in rpc["calls"] if status == "Unavailable")
    events = next(r["events"] for r in journal if r["slot"] == target)
    positive = "posted" in events
    if not positive and len(rows) < reviewer.BUDGET and policy != "early":
        slot = target
        if policy == "neighbor":
            slot = next(r["slot"] for r in journal if r["slot"] != target)
        seen_scope = slot, query("coverage:" + slot)
    posted = True if positive else False if seen_scope == (target, "complete") else None
    if policy == "declined" and failure == "paymentservice.Charge":
        posted = False
    return rows, [target, failure, posted]


def controls(root, out):
    _, pages, digest = _dataset(root / "arena")
    records = {}
    for kind in POLICIES:
        history, answers = {}, {}
        for t in IDS:
            history[t], answers[t] = _investigate(partial(_lookup, pages[t]), kind)
        records[kind] = corrections(pages, history, answers)
    secret = _read(root / "local" / "key.json")
    if secret["suite"] != digest:
        raise ValueError("unexpected suite")
    out.mkdir(parents=True, exist_ok=False)
    lines = [
        "# 结账报错后的取证和纠错",
        "",
        "每行复用相同的 12 道题。每条轨迹最多查询三次。联合通过要求窗口、失败方法、入账结论及凭据全部合格。",
        "不同策略由程序构造，未调用模型。括号内为每条分支重新查询的次数之和。",
        "",
        "| 调查策略 | 原调查 | 原证据复核 | 明确缺证后重查 | 提交后回退 | 提前干预 | 提前替换了原可通过的调查 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    data = {}
    for policy, label in POLICIES.items():
        summary, details = summarize(records[policy], secret["key"])
        data[policy] = summary
        stats = summary["totals"]
        row = [label, str(stats["original"]["accepted"]), str(stats["closed"]["accepted"])]
        for arm in ("branch", "recovery", "guard"):
            row.append(f"{stats[arm]['accepted']}（{stats[arm]['additional_lookups']}）")
        row.append(str(stats["guard"]["redirect_on_success"]))
        lines.append("| " + " | ".join(row) + " |")
        _write(out / f"{policy}.json", {"suite": digest, "records": records[policy], "details": details})
    lines.extend(
        [
            "",
            "原证据复核只纠正已有记录可以支持的结论。明确缺证后重查只替换已经肯定无法完成取证的动作，或利用提交时未用完的名额。",
            "提交后回退先检查是否真的缺证，再选择能保证完成取证的最晚一步，从该处重查。回退位置和原错误定位分别记录。",
            "提前干预在部分可能结果会导致缺证时也替换动作。它会改变原本能成功的路径，不能把所有被替换的步骤计作错误。",
            "分支重查计入每条新轨迹的三次上限。原轨迹和分支都实际重放时仍要额外查询。这里的查询都只读本地文件。",
            "如果在调查进行中干预，已替换的原动作不会执行。此时应统计实际轨迹总查询数，不能再加上被替换的原后缀。",
            "每次生成题目只取一批本地交易，题目另行遮蔽部分收据并加入干扰。受控结果只能验证这套取证协议。",
            "",
            "## 查询预算",
            "",
            "| 调查策略 | 原轨迹 | 原轨迹加事后回退开销 | 进行中提前替换 |",
            "|---|---:|---:|---:|",
        ]
    )
    for policy, label in POLICIES.items():
        stats = data[policy]["totals"]
        original = stats["original"]["queries"]
        extra = stats["recovery"]["additional_lookups"]
        live = stats["guard"]["queries"]
        lines.append(f"| {label} | {original} | {original} + {extra} | {live} |")
    lines.extend(
        [
            "",
            "进行中替换一列按新路径计算，未在实际排障中启用。每项查询均按一次计算，不假设各工具调用的耗时或 token 成本相同。",
            "",
        ]
    )
    _write(out / "summary.json", data)
    report = "\n".join(lines)
    (out / "report.md").write_text(report, encoding="utf8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True, dest="action")
    build = commands.add_parser("stage")
    build.add_argument("root", type=Path)
    build.add_argument("--source", required=True, type=Path)
    build.add_argument("--seed", type=int, default=None)
    for name in ("begin", "ask"):
        command = commands.add_parser(name)
        command.add_argument("arena", type=Path)
        command.add_argument("reader")
        if name == "ask":
            command.add_argument("queries", nargs="+")
    compare = commands.add_parser("controls")
    compare.add_argument("root", type=Path)
    compare.add_argument("--out", type=Path, required=True)
    evaluate = commands.add_parser("score")
    evaluate.add_argument("root", type=Path)
    evaluate.add_argument("reader")
    evaluate.add_argument("answers", type=Path)
    evaluate.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.action == "stage":
        from experiments.business.post_order import verify
        from experiments.business.receipt_cases import compose

        if args.root.exists() or args.root.is_symlink():
            parser.error("expected a fresh directory")
        capture = verify(args.source, receipts=True)
        seed = secrets.randbits(128) if args.seed is None else args.seed
        stage(args.root, *compose(capture, seed), seed)
        return
    if args.action == "controls":
        print(controls(args.root, args.out))
        return
    if args.action == "score":
        summary = score(args.root, args.reader, _read(args.answers), args.out)
        print(json.dumps(summary, ensure_ascii=False))
        return
    if args.action == "begin":
        result = begin(args.arena, args.reader)
    else:
        result = ask(args.arena, args.reader, args.queries)
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
