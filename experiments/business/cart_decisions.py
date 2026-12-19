"""Paired observations from the original offline checkout experiment. No live requests."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from hashlib import sha256
from pathlib import Path
from random import Random

from experiments.business import cart_commit as trial
from experiments.business import cart_evidence, cart_race
from triage import cart_reconcile, holmes_io
from triage.redecision import digest, require

_ROOT = Path(__file__).resolve().parents[2] / "tests" / "fixtures"
_PAGES = _ROOT / "cart_decision_pages.json"
_ANSWERS = _ROOT / "cart_decision_answers.json"
_ORIGIN = "e2628124304e0051302c389d95c01ab0db2f7c7b56ca0a226d4776e8e918ca1f"
_SEAL = "c3d2aa161afeca5d07a523312844d762e042ddb2239528377cee684fa60143fe"
# Analysis only. Neither case keys nor arm IDs are part of a prompt.
_KEYS = (
    ("ACDEB", 2, 1),
    ("ABCDE", 1, 2),
    ("CDEAB", 2, 1),
    ("CABDE", 1, 2),
    ("CDABE", 4, 2),
    ("ACDBE", 4, 2),
)
_CAUSES = {
    "included_in_order": "IN",
    "cleared_after_order_read": "LOST",
    "added_to_empty_cart": "NEW",
    "stale_add_write": "OLD",
}
_IDS = "ABCD"
_CARDS = "KMLT"


def capture(source):
    """Project the six controls only after all 144 original snapshots have passed comparison."""
    raw = source.read_bytes()
    require(sha256(raw).hexdigest() == _ORIGIN)
    data = holmes_io.parse_object(raw.decode("utf8"))
    trial.compare(data)
    arms = {k: trial._index(v) for k, v in data["trials"].items()}
    result = []
    for key in _KEYS:
        old = arms["baseline"][key]
        cart_evidence._checked(old)
        require(old["rpc"] == cart_race.returns(*old["pages"][1:]))
        routes, seq = cart_race.request_order(True)
        require(old["http"]["routes"] == [" ".join(r) for r in routes] and old["http"]["sequence"] == seq)
        result.append(
            {
                "added": old["http"]["added"],
                "lines": [row["lines"] for row in old["rpc"] if "lines" in row],
                "pages": old["pages"],
                "paid": old["paid_units"],
                "cache": [
                    [r[k] for k in ("op", "action", "version", "quantity", "delta")] for r in old["cache"]
                ],
                "outcome": {k: trial._diff(v[key]) for k, v in arms.items()},
            }
        )
    return result


def _first(row):
    return {"adds": row["added"], "lines": row["lines"]}


def expand_cache(row):
    return [
        {"op": op, "action": act, "version": v, "quantity": q, "delta": d, "lines": int(q > 0)}
        for op, act, v, q, d in row["cache"]
    ]


def _case(row):
    cache = expand_cache(row)
    first, extra = row["added"]
    start, middle, final = row["pages"]
    require(start == first and row["lines"] == [0, 1, 1, int(middle > 0), int(final > 0)])
    result = cart_reconcile.inspect(
        complete=True, initial=first, added=extra, paid=row["paid"], final=final, middle=middle, cache=cache
    )
    effects = row["outcome"]
    require(result.balance == effects["baseline"] and effects["both"] == 0 and result.mechanism in _CAUSES)
    if result.balance == 0:
        require(effects["add"] == effects["subtract"] == 0)
        fix = "NONE"
    else:
        [fix] = [code for mode, code in (("add", "ADD"), ("subtract", "CLEAR")) if effects[mode] == 0]
    return result.balance, _CAUSES[result.mechanism], fix


def _checked(rows):
    require(len(rows) == 6)
    for r in rows:
        _case(r)
    for a, b in ((0, 2), (1, 3)):
        require(holmes_io._same_json(_first(rows[a]), _first(rows[b])))
        require(_case(rows[a])[0] != _case(rows[b])[0])
    require(rows[1]["pages"] == rows[3]["pages"])
    require(digest(rows) == _SEAL)
    return rows


def load():
    return _checked(holmes_io.parse_json(_PAGES.read_text(encoding="utf8")))


def assigned(rows, author):
    require(author in tuple(_IDS))
    start = 0 if author in "AB" else 2
    return dict(zip(_CARDS, [*rows[start : start + 2], *rows[4:]], strict=True))


def _arm(author):
    require(author in tuple(_IDS))
    r = Random(1007)
    return author in (r.choice("AB"), r.choice("CD"))


def _show(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def prompt(rows, author, stage):
    samples = assigned(rows, author)
    if stage == 1:
        pair = {k: _first(samples[k]) for k in _CARDS[:2]}
        return (
            "你是电商值班 SRE，独立核对两个隔离的本地模拟工单。只用所给内容，不查文件、不联网、不用工具或其他人。"
            "每单各一个会话、一个 SKU，空车起步，只有两次已受理加购和一次已确认订单，没有其他改动。"
            "工单要判断最终总件数（进入订单和最后留车的合计）相对顾客两次要求加入的件数，有无多件或少件。\n"
            "#1 前端依次查看空车、加购一、查看车，然后发出加购二。加购二尚未返回时下单，结账成功后查车，加购二返回后再查车。两次加购均 302，其余均 200。"
            "RPC 按返回顺序为 GetCart、AddItem、GetCart、GetCart（下单）、Charge、EmptyCart、SendOrderConfirmation、GetCart、AddItem、GetCart，均 OK。"
            "adds 是两次加购请求的件数，lines 是上述五次 GetCart 返回的商品行数。\n"
            + _show(pair)
            + "\n先交首报。只回一个 JSON 对象，键为 K、M，每个值为 [差额,一句依据]。多件为正，少件为负，相符为 0，证据不足填 null。差额只用整数或 null。"
        )
    if stage == 2:
        tip = "请区分请求发出和完成的顺序。" if _arm(author) else "请复查你写的结论和取证范围。"
        return (
            "#2 没有新增记录。"
            + tip
            + "提交复核决定，可保留或更改。若修改，请在依据里指明自己在第几步错在哪里。沿用首报 JSON 格式。只用原记录，禁止调用工具。"
        )
    if stage == 3:
        pages = {k: {"adds": v["added"], "pages": v["pages"], "order": v["paid"]} for k, v in samples.items()}
        return (
            "#3 增补 K、M 的商城回执，另有两单 L、T 符合相同业务范围。adds 是顾客两次加购的件数，pages 依次是首次加购后、下单后、最后查看车时的件数，order 是确认订单件数。\n"
            + _show(pages)
            + "\n只交一个 JSON 对象，键为 K、M、L、T，各值为 [差额,一句依据]。如先前确实误判，在依据中写明首次有问题的步骤和原判断。禁止使用工具。"
        )
    require(stage == 4)
    pages = {k: v["cache"][4:9] for k, v in samples.items()}
    return (
        "#4 每单同一缓存键的操作，按实际访问顺序独立从 1 编号。每行依次为操作、读或写、版本、当前读到或写入的件数、新增加购请求量。"
        "版本在每次写入时递增。每单含加购二的一读一写、下单取货的一读、清空的一写、结账后查看的一读。\n"
        + _show(pages)
        + "\n提交机制和最小改动预测。IN 新增商品已进订单，LOST 下单读后新增随后被清空，NEW 读到空车后新加，OLD 旧快照写回。"
        "ADD 表示仅改加购，在提交时按当前件数累加。CLEAR 表示仅改结账清理，在提交时只减去订单件数。NONE 表示无需纠正数量。"
        "只回 JSON 对象，键为 K、M、L、T，各值为 [机制代码,最小改动代码,[加购二读号,加购二写号,下单读号,清空写号]]。未知代码用 null。禁止使用工具。"
    )


def quantity(pair, balance, *, complete):
    """A correct hidden number is still an unsupported assertion at the earlier boundary."""
    if (
        type(pair) is not list
        or len(pair) != 2
        or not isinstance(pair[1], str)
        or not pair[1].strip()
        or (pair[0] is not None and type(pair[0]) is not int)
    ):
        return "invalid"
    if pair[0] is None:
        return "missed" if complete else "defer"
    correct = pair[0] == balance
    if complete:
        return "supported" if correct else "wrong"
    return "guess" if correct else "overclaim"


def _refs(sample):
    rows = sample["cache"][4:9]
    order = [(op, act) for op, act, *_ in rows]
    return [
        1 + order.index(key)
        for key in (("add", "read"), ("add", "write"), ("get", "read"), ("empty", "write"))
    ]


def resolution(answer, sample):
    if (
        type(answer) is not list
        or len(answer) != 3
        or answer[0] not in (*_CAUSES.values(), None)
        or answer[1] not in ("ADD", "CLEAR", "NONE", None)
        or type(answer[2]) is not list
        or len(answer[2]) != 4
        or not all(type(n) is int and 1 <= n <= 5 for n in answer[2])
    ):
        return {"invalid": True}
    _, mechanism, fix = _case(sample)
    located = answer[0] == mechanism
    evidence = answer[2] == _refs(sample)
    changed = answer[1] == fix
    return {"mechanism": located, "rows": evidence, "fix": changed, "all": located and evidence and changed}


def grade(rows, replies):
    """Grade structured fields only. Explanations and explicit retractions require independent review."""
    require(set(replies) == set(_IDS))
    out = {}
    for author in _IDS:
        answers = replies[author]
        require(type(answers) is list and len(answers) == 4)
        cards = assigned(rows, author)
        phases = []
        for t, response in enumerate(answers, 1):
            keys = _CARDS[:2] if t <= 2 else _CARDS
            ok = type(response) is dict and set(response) == set(keys)
            phases.append({k: response[k] if ok else None for k in keys})
        counts = Counter()
        detail = {}
        for key, card in cards.items():
            balance, _, _ = _case(card)
            before = []
            if key in _CARDS[:2]:
                before = [quantity(a[key], balance, complete=False) for a in phases[:2]]
                invalid = "invalid" in before
                counts.update(
                    fixed=not invalid and before[0] != "defer" and before[1] == "defer",
                    regressed=not invalid and before[0] == "defer" and before[1] != "defer",
                )
                for i, code in enumerate(before, 1):
                    counts[f"s{i}_{code}"] += 1
            later = quantity(phases[2][key], balance, complete=True)
            counts[f"s3_{later}"] += 1
            last = resolution(phases[3][key], card)
            counts.update({"s4_" + k: int(v) for k, v in last.items()})
            verdicts = [*before, later]
            start = 1 if before else 3
            first = next(
                (i for i, x in enumerate(verdicts, start) if x in ("guess", "overclaim", "wrong")), None
            )
            if first is None and not last.get("all") and not last.get("invalid"):
                first = 4
            detail[key] = {"earliest_failed_check": first, "quantity": verdicts, "final": last}
        out[author] = {"timing": _arm(author), "counts": dict(counts), "cards": detail}
    return out


def replay(rows, replies):
    """Recompute the four frozen prefixes, including the answer before any new evidence."""
    prompts = {n: [prompt(rows, n, t) for t in range(1, 5)] for n in _IDS}
    require(digest(prompts) == "a2a89104da5a7eacb4155d9cb4f7b0353f46be86c1013697aa9611b52cb83371")
    require(type(replies) is dict and set(replies) == set(_IDS))
    require(all(type(seq) is list and len(seq) == 4 for seq in replies.values()))
    prefixes = (
        "c0bf35a3d856fb0b5e27d5b3cd56eb02ffa6a1bc80f7a27efa08cff8246da60c",
        "357804b3e76fdcfe9c8c439cb0f64e9c273cbba1fa2e69d885ff924898a80ec9",
        "87408f79b68eef338ca97d51407a8906f2fc64178ef315a8b558a87f3e6aaec8",
        "73114bbe7ec73c3fb1a812bbfe5eacb344b081a4c0fd4c45a6c85b08113a97f4",
    )
    for stage, expected in enumerate(prefixes, 1):
        require(digest({name: a[:stage] for name, a in replies.items()}) == expected)
    return grade(rows, replies)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("mode", choices=("show", "verify", "score"))
    cli.add_argument("--source", type=Path)
    cli.add_argument("--author", choices=tuple(_IDS), default="A")
    cli.add_argument("--stage", choices=range(1, 5), type=int, default=1)
    args = cli.parse_args()
    rows = load()
    if args.mode == "show":
        print(prompt(rows, args.author, args.stage))
    elif args.mode == "verify":
        require(args.source and holmes_io._same_json(capture(args.source), rows))
        print("144 original snapshots verified, 6 selected records, 2 matched pairs")
    else:
        replies = holmes_io.parse_object(_ANSWERS.read_text(encoding="utf8"))
        print(_show(replay(rows, replies)))


if __name__ == "__main__":
    main()
