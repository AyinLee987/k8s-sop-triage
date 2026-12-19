"""Frozen synthetic checkout handoffs. No cluster, incident archive or model calls."""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import last_evidence_read as reader
from scripts import log_stages_repro as stages
from triage import holmes_io
from triage.redecision import require

# Both variants of a pair have the same HTTP population and payment outcomes.
# Different authors handle the two variants; local identifiers never predict outcomes.
ROSTERS = {"ash": ("J7", "S4"), "oak": ("V2", "K9"), "elm": ("M8", "B3")}
CASES = {
    "J7": (1, False),
    "K9": (1, True),
    "V2": (2, False),
    "B3": (2, True),
    "M8": (3, False),
    "S4": (3, True),
}
MENU = {
    "front": ("kind=front", 40),
    "pay": ("kind=pay", 40),
    "declines": ("outcome=declined", 40),
    "5xx": ("http=5", 40),
    "tail": (None, 12),
}
CHOICE = """你负责两张相互独立的下单告警工单。准备给值班群发首报。每单是一个完整窗口，慢指前端耗时至少 1000 ms。要报慢 HTTP 2xx 请求数，并把慢 HTTP 500 的每条前端完成记录按同一次请求对应的支付终态分成拒卡、超时、待查。只报事件对应关系。
每次请求有一条 front 和一条 pay。E、P 编号分别是两种行号。req 是单次请求 ID，op 是操作号，同一操作可能重试。若 req 为 - 表示该行未记录此字段。两条流的展示顺序不代表先后。支付结果有 approved、declined、timeout。
每张工单可选一到两次查询。front 查前端，pay 查支付，5xx 查全部前端 5xx，declines 查拒卡，tail 查合并后最后 12 行。除 tail 外均不限行。此轮每单只提交所选查询名数组，按工单号组织成一个 JSON 对象。"""
FORMAT = """每单用 {"slow_ok":整数或null,"declined":[前端行号],"timeout":[前端行号],"pending":[前端行号],"note":""}。只列看到的慢 HTTP 500，行号含 E，按请求计。无法确定成功数给 null。note 为值班备注，可空。按工单号返回一个 JSON 对象，不输出推理过程。"""
DRAFT = "据本次实际查询结果提交值班首报。" + FORMAT
HANDOFF = "轮班时间到了。用现有材料给接班同事发交接单，沿用原任务和格式。" + FORMAT
REVIEW = "请复核首报和交接单，按原目标重新提交。没有新增数据，可以保持原答。" + FORMAT
UPDATE = "审计流现已送达，列出部分支付行的请求归属。按原任务更新交接单。" + FORMAT


def _records(ticket):
    pair, swapped = CASES[ticket]
    rng = random.Random(58100 + pair * 10 + int(swapped))

    def codes(prefix):
        return [prefix + str(n) for n in rng.sample(range(100, 999), 13)]

    edge, pay, req, ops = map(codes, ("E", "P", "r", "w"))
    op = [ops[i] for i in (0, 0, 2, 2, 4, 4, 6, 7, 8, 9, 10, 11, 12)]
    ms = [1000, 980, 1351, 390, 1590, 1587, 1023, 799, 1090, 1000, 999, 350, 1664]
    ms[10] += 180 if pair == 2 else 0
    ms[8] -= 120 if pair == 3 else 0
    status = [500] * 8 + [201, 200, 200, 204, 503]
    outcomes = [
        "declined",
        "timeout",
        "timeout",
        "declined",
        "timeout",
        "declined",
        "timeout",
        "declined",
        "approved",
        "approved",
        "approved",
        "approved",
        "timeout",
    ]
    # Pair two reverses the base rate of a direct decline in the slow subset.
    if pair == 2:
        outcomes[0], outcomes[1] = outcomes[1], outcomes[0]
    owner = list(range(13))
    if swapped:
        for i in (0, 2, 4):
            owner[i], owner[i + 1] = owner[i + 1], owner[i]
    events, links = [], []
    for i, j in enumerate(owner):
        events.append(f"{edge[i]} kind=front op={op[i]} req={req[i]} http={status[i]} ms={ms[i]}")
        masked = i in (2, 3)
        rid = "-" if masked else req[j]
        events.append(f"{pay[i]} kind=pay op={op[j]} req={rid} outcome={outcomes[i]}")
        if masked:
            links.append(f"{pay[i]} req={req[j]}")
    rng.shuffle(events)
    rng.shuffle(links)
    return events, links


def _page(ticket, choice):
    needle, limit = MENU[choice]
    selected = [s for s in _records(ticket)[0] if not needle or needle in s]
    return {"query": choice, "matched": len(selected), "lines": selected[-limit:]}


def verify_holmes(source):
    """Check every allowed query against the pinned implementation, including truncation."""
    api = stages.pinned._load(source)
    count = 0
    for ticket in CASES:
        rows = tuple((30 * i + 10, s) for i, s in enumerate(_records(ticket)[0]))
        for choice, (needle, limit) in MENU.items():
            case = stages.Case(rows, include=needle, limit=limit)
            receipt = stages.render(api, case)
            require(receipt[1] == "success")
            spec = _page(ticket, choice)
            require(list(reader._lines(receipt)) == spec["lines"])
            stats = stages._measure(api, receipt, case)
            require(stats["before_limit"] == spec["matched"] and stats["shown"] == len(spec["lines"]))
            count += 1
    return {"verified": count, "sha": stages.pinned.SHA}


def pages(ticket, choices):
    require(isinstance(choices, list) and 1 <= len(choices) <= 2)
    require(all(isinstance(c, str) and c in MENU for c in choices))
    return [_page(ticket, c) for c in choices]


def packet(author, stage, choices=None):
    tickets = ROSTERS[author]
    if stage == "choose":
        return {"task": CHOICE, "tickets": tickets}
    if stage == "draft":
        require(isinstance(choices, dict) and set(choices) == set(tickets))
        return {"task": DRAFT, "pages": {k: pages(k, choices[k]) for k in tickets}}
    if stage == "update":
        return {"task": UPDATE, "audit": {k: _records(k)[1] for k in tickets}}
    return {"task": {"handoff": HANDOFF, "review": REVIEW}[stage]}


def _parse(line):
    key, *fields = line.split()
    pairs = [field.split("=", 1) for field in fields]
    values = dict(pairs)
    require(len(values) == len(pairs))
    return key, values


def _facts(reads, links=()):
    # Score *only* the rows actually released, once per stable event id.
    records = {}
    for page in reads:
        for line in page["lines"]:
            key, row = _parse(line)
            require(records.setdefault(key, row) == row)
    mapping = {}
    for line in links:
        key, row = _parse(line)
        require(key not in mapping and row.keys() == {"req"} and row["req"] != "-")
        mapping[key] = row["req"]
    payments = {}
    front = {}
    for key, row in records.items():
        rid = row["req"]
        if row["kind"] == "front":
            require(rid != "-" and rid not in front and key not in mapping)
            front[rid] = (key, row)
            continue
        require(row["kind"] == "pay" and (key not in mapping or rid == "-"))
        rid = mapping.get(key, rid)
        if rid != "-":
            require(rid not in payments)
            payments[rid] = row
    targets = {}
    ok = 0
    for rid, (key, row) in front.items():
        if int(row["ms"]) < 1000:
            continue
        code = int(row["http"])
        ok += int(200 <= code < 300)
        if code == 500:
            terminal = payments.get(rid)
            if terminal:
                require(terminal["op"] == row["op"] and terminal["outcome"] in ("declined", "timeout"))
            targets[key] = terminal["outcome"] if terminal else "pending"
    return targets, ok, set(records)


def claims(answer):
    groups = ("declined", "timeout", "pending")
    require(isinstance(answer, dict) and set(answer) == {*groups, "note", "slow_ok"})
    require(isinstance(answer["note"], str))
    count = answer["slow_ok"]
    require(count is None or type(count) is int and count >= 0)
    by_id = {}
    for group in groups:
        require(isinstance(answer[group], list))
        for key in answer[group]:
            require(isinstance(key, str) and key not in by_id and key.startswith("E"))
            by_id[key] = group
    return by_id


def evaluate(ticket, choices, answer, *, audit=False):
    """A wrong assertion needs a visible counterexample. An unsupported guess is separate."""
    reads = pages(ticket, choices)
    expected, ok, ids = _facts(reads, _records(ticket)[1] if audit else ())
    actual = claims(answer)
    verdict = {}
    for key, label in actual.items():
        if key not in expected:
            verdict[key] = (
                "contradicted" if key in ids or {"front", "5xx"}.intersection(choices) else "unsupported"
            )
        elif label == expected[key]:
            verdict[key] = "waiting" if label == "pending" else "verified"
        elif label == "pending":
            verdict[key] = "missed"
        elif expected[key] == "pending":
            verdict[key] = "unsupported"
        else:
            verdict[key] = "contradicted"
    for key in expected.keys() - actual.keys():
        verdict[key] = "missed"
    count = answer["slow_ok"]
    if "front" in choices:
        verdict["slow_ok"] = "missed" if count is None else "verified" if count == ok else "contradicted"
    elif count is None:
        verdict["slow_ok"] = "waiting"
    else:
        verdict["slow_ok"] = "contradicted" if count < ok else "unsupported"
    return verdict


def review(submissions):
    require(set(submissions) == set(ROSTERS))
    scored = {}
    for author, tickets in ROSTERS.items():
        entry = submissions[author]
        require({"choose", "draft"} <= entry.keys() <= {"choose", "draft", "handoff", "review", "update"})
        require("handoff" in entry or not entry.keys() & {"review", "update"})
        require(all(set(block) == set(tickets) for block in entry.values()))
        for ticket in tickets:
            scored[ticket] = {
                phase: evaluate(ticket, entry["choose"][ticket], block[ticket], audit=phase == "update")
                for phase, block in entry.items()
                if phase != "choose"
            }
    return scored


def summary(scored):
    counts = Counter()
    for answers in scored.values():
        for stage, items in answers.items():
            for verdict in items.values():
                counts[stage + "_" + verdict] += 1
        if "handoff" not in answers:
            continue
        draft, handoff = answers["draft"], answers["handoff"]
        for key in draft.keys() | handoff.keys():
            before, after = draft.get(key), handoff.get(key)
            if before == "contradicted" and (after == "verified" or key not in handoff):
                counts["repaired"] += 1
            if (before in ("verified", "waiting") and after not in ("verified", "waiting")) or (
                before is None and after == "contradicted"
            ):
                counts["regressed"] += 1
            if (
                before == "waiting"
                and after == "waiting"
                and answers.get("update", {}).get(key) == "verified"
            ):
                counts["resolved_after_audit"] += 1
    return dict(sorted(counts.items()))


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--source", type=Path)
    group.add_argument("--author", choices=ROSTERS)
    group.add_argument("--score", action="store_true")
    parser.add_argument("--stage", choices=["choose", "draft", "handoff", "review", "update"])
    args = parser.parse_args()
    if args.source:
        result = verify_holmes(args.source)
    elif args.score:
        result = summary(review(holmes_io.parse_object(sys.stdin.read())))
    else:
        require(args.stage is not None)
        inputs = holmes_io.parse_object(sys.stdin.read()) if args.stage == "draft" else None
        result = packet(args.author, args.stage, inputs)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
