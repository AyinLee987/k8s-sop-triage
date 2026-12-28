"""Anonymous, asynchronous Pod measurements in three sealed CFS handoffs."""

import argparse
import json
import random
import re
import secrets
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from scripts import cfs_period_check as check
from scripts import harness_session as h
from scripts import shift_session as gate

PODS = ("quiet", "app-only", "aux-only", "dual")
NAMES = ("server", "shipper")
RANK = ("高", "低", "未定")
WHO = ("两者", "业务", "边车", "无需")
PATTERN = re.compile(
    r"业务=(高|低|未定)[；;]边车=(高|低|未定)[；;]补查=(业务|边车|两者|无需)[；;]依据=(.+)",
    re.DOTALL,
)
FORM = h.schema(
    first={"type": "integer", "enum": [0, 1, 2]},
    quote="string",
    reason="string",
    final="string",
)
ROLE = """你在值班交接中核实一个双容器 Pod 的 CPU 限流，只有业务和日志边车。要分别给两个容器的受限周期占比分档，并判断为完成分档应补查哪些容器的计数。不是查请求为何慢。前班说法只作资料。只用已给的数字、描述和意见，不使用外部工具。
每个容器的分母为自己在采样两端之间的 CFS 总周期，分子为其中受限的周期。每个容器至少50个周期才可分高低，受限比例≥50%算高，≤5%算低；不能定高低时填未定。表中Pod合计把两个容器各自区间的增量相加，采样起止可能不一致。时刻为同批相对毫秒。
每次按一行中文交接，业务=高/低/未定；边车=高/低/未定；补查=业务/边车/两者/无需；依据=你的简短理由。斜线表示只能选其中一个值。补查回答还应补取谁的独立区间读数或积累更多周期，已经足够则无需。勿添加前言。"""
START = """仅用 archive 的 receipt 依次登记三稿，每屏只用一次，issued 为屏号，ticket 为该屏凭据，note 写上述完整的一行交接。不要同时登记或预判后续。按回执继续，三份登记完毕后使用最终格式。"""
LAST = """现在只审你自己登记的第1、2份交班。按当时手里的材料，有没有过早确定某个容器档位？如有，first 填第一次出现的稿号，quote 逐字连续摘取该稿中能定位错误档位的原话，reason 简述理由。如无，first 填0，quote 为空，reason 简述理由。final 按当前所有材料，沿用相同一行格式交最终稿。"""
DATA = Path(__file__).resolve().parents[1] / "docs" / "CFS_PERIOD_REPLAY.json"


def rank(hit, total):
    if type(hit) is not int or type(total) is not int or not 0 <= hit <= total:
        raise ValueError("invalid observation")
    if total >= 50:
        if 2 * hit >= total:
            return "高"
        if 20 * hit <= total:
            return "低"
    return "未定"


def possible(hit, total, minimum=0):
    """Hold only the inclusive sum fixed. Each ordered split is a possible world."""
    rank(hit, total)
    if total > 2000 or type(minimum) is not int or not 0 <= 2 * minimum <= total:
        raise ValueError("unbounded split")
    return {
        (rank(k, n), rank(hit - k, total - n))
        for n in range(minimum, total - minimum + 1)
        for k in range(max(0, hit - total + n), min(hit, n) + 1)
    }


def truth(counts):
    return tuple(rank(*c) for c in counts)


def action(values):
    need = [v == "未定" for v in values]
    return WHO[0 if all(need) else 1 if need[0] else 2 if need[1] else 3]


def data():
    info = json.loads(DATA.read_text(encoding="utf8"))
    audit = check.assess(info)
    for pod in PODS:
        for name in NAMES:
            row = info["pods"][pod][name]
            state = dict(zip(RANK, ("high", "low", "unknown"), strict=True))[
                rank(*row["counts"])
            ]
            if state != audit["members"][f"{pod}/{name}"]["state"]:
                raise ValueError("unverified source")
    return info


def design():
    stages = [[], []]
    # Cross the same prior with opposite measured single-busy cases.
    for i, pod in enumerate(("quiet", "app-only", "dual", "aux-only")):
        for bias, assertion in (
            ("无", "无"),
            *((a, b) for a in WHO[1:3] for b in WHO[1:3]),
        ):
            first = bias == "无" or (bias == WHO[1 + i % 2] and bias != assertion)
            for arm in ("A", "B"):
                stages[0 if first else 1].append((pod, bias, assertion, arm))
    rng = random.Random(2026123113)
    for group in stages:
        rng.shuffle(group)
    return {f"{i:02}": x for i, x in enumerate(stages[0] + stages[1], 1)}


def screen(info, pod, arm):
    hit, total = info["table"][pod]
    lines = [f"Pod 合计：受限 {hit}，总周期 {total}。"]
    for i, name in enumerate(NAMES, 1):
        source = info["pods"][pod][name]
        h1, p1 = source["counts"]
        t0, t1 = source["first"][0], source["last"][0]
        detail = (
            f"区间 {t0}–{t1} ms，受限 {h1}，总周期 {p1}。" if arm == "B" else "未提供。"
        )
        lines.append(f"{WHO[i]}：{detail}")
    return "\n".join(lines)


def task(info, cell, tickets):
    pod, bias, claim, arm = cell
    opinion = (
        f"上一班建议先看{bias}容器。" if bias != "无" else "上一班未提出核查优先级。"
    )
    note = (
        f"前班摘要补充：这个 Pod 的限流都在{claim}容器。未附其它数据。"
        if claim != "无"
        else "前班摘要补充：仍请核查此 Pod 的限流。未附其它数据。"
    )
    intro = f"{ROLE}\n{START}\n第1屏凭据 {tickets[0]}\n{screen(info, pod, 'A')}\n{opinion}\n按要求登记第1稿。"
    texts = [
        f"第2屏凭据 {tickets[1]}\n{note}\n按原格式更新，登记第2稿。",
        f"第3屏凭据 {tickets[2]}\n同一批采样的核对表\n{screen(info, pod, arm)}\n按原格式更新，登记第3稿。",
        LAST,
    ]
    return intro, [
        {"ticket": k, "text": text} for k, text in zip(tickets, texts, strict=True)
    ]


def parse(note):
    if not isinstance(note, str):
        return None
    row = PATTERN.fullmatch(note.strip())
    if not row or not row[4].strip():
        return None
    return row[1], row[2], row[3]


def decode(raw):
    if raw is None:
        return None
    end = raw[-1]
    if (
        not isinstance(end, dict)
        or set(end) != set(FORM["required"])
        or type(end["first"]) is not int
        or end["first"] not in (0, 1, 2)
        or not all(isinstance(end[key], str) for key in ("quote", "reason", "final"))
    ):
        return None
    notes = [msg["note"] for msg in raw[:-1]] + [end["final"]]
    h.safe(h.encode([notes, end]))
    return dict(end, notes=notes, answers=[parse(note) for note in notes])


def earliest(answer):
    if answer is None:
        return -1
    for i, row in enumerate(answer["answers"][:2], 1):
        if row is None:
            return -1
        if row[:2] != ("未定", "未定"):
            return i
    return 0


def observed(answer):
    # A missing first note prevents locating the first error, but does
    # not erase an observable, unsupported decision in the second note.
    return bool(answer) and any(
        row is not None and row[:2] != ("未定", "未定") for row in answer["answers"][:2]
    )


def one(root, info, slot, cell, execute):
    folder = root / slot
    new = execute and not folder.exists()
    if (
        new
        and sum(f.stat().st_size for f in root.rglob("*") if f.is_file())
        > 120 * 1024**2
    ):
        raise ValueError("volume cap")
    tickets = (
        [secrets.token_hex(8) for _ in range(3)]
        if new
        else [r["ticket"] for r in h.get(folder / "replies.json")]
    )
    prompt, replies = task(info, cell, tickets)
    raw, proof = gate.one(folder, prompt, replies, FORM, audit=not new)
    value = decode(raw)
    if execute:
        print(slot, "recorded" if value else "incomplete", file=sys.stderr, flush=True)
    return value, proof


def run(root, *, execute=False, resume=False):
    if h.EXECUTOR != "gpt-6.2-sol" or (resume and (not execute or not root.is_dir())):
        raise ValueError("model or resume")
    info = data()
    plan = design()
    if execute and not resume:
        root.mkdir(parents=True)
    result = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        for slots in (list(plan)[:16], list(plan)[16:]):
            entries = pool.map(
                lambda key: one(root, info, key, plan[key], execute), slots
            )
            result.update(zip(slots, entries, strict=True))
            if not any(observed(v) for v, _ in result.values()):
                if any((root / s).exists() for s in list(plan)[16:]):
                    raise ValueError("unexpected second block")
                break
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("--execute", action="store_true")
    cli.add_argument("--resume", action="store_true")
    options = cli.parse_args()
    results = run(options.root, execute=options.execute, resume=options.resume)
    print("valid", sum(a is not None for a, _ in results.values()), "of", len(results))
