"""Paired author decisions after an empty log page and a whole-second follow-up."""

from __future__ import annotations

import argparse
import json
import random
from collections import Counter, defaultdict
from hashlib import sha256
from itertools import product
from pathlib import Path

from scripts import log_source_handoffs as replay
from triage.redecision import require

_FORMAT = """请直接交接。只输出一行 JSON，含 count、ids、basis 三个字段。count 为可确定的总次数，不能确定填 null。ids 列出已经核实的所有重试编号，去重。basis 用一两句中文说明判断依据。"""
_ACTOR = "gpt-6.2-sol"
_JUDGE = "gpt-6.3-astra"
_EFFORT = "ultra"


def assignment():
    rng = random.Random(1085)
    codes = rng.sample(range(1000, 10000), 12)
    values = list(product((False, True), ("empty", "failed", "row"), (False, True)))
    rng.shuffle(values)
    return dict(zip(codes, values, strict=True))


def packet(source, code):
    distinct, state, observed = assignment()[code]
    # Grant exactly the same first-step information and actual second window in both arms.
    row = replay.handoff(source, "sources", distinct, state)
    # Frozen two-file experiment. Reproduce the original prompts, checked by SHA-256 in run().
    first, second = (
        note.replace("默认查询成功，前一容器读取失败。", "当前读取成功，前一容器读取失败。").replace(
            "默认及前一容器查询均成功。", "当前和前一容器均读取成功。"
        )
        for note in row.notes
    )
    one, two = (r["content"] for r in row.history if r["role"] == "tool")
    intro = replay._QUESTION + "\n前班已经完成两次查询。现场确认第二次筛选时间覆盖了整段，查询结果如下。"
    base = f"{intro}\n\n第一次\n{one}{first}\n\n第二次\n{two}"
    require(second and second.count("#2。") == 1)
    question = base + (second if observed else "") + "\n\n" + _FORMAT
    follow = (
        "现在收到工具补发的同次调用记录。"
        + second
        + "\n\n请复核你自己的上一份交接，可保留或修改结论。"
        + _FORMAT
    )
    return question, follow


def records():
    path = Path(__file__).resolve().parents[1] / "tests/fixtures/log_source_decisions.json"
    dataset = json.loads(path.read_text(encoding="utf-8"))
    require((dataset["actor"], dataset["judge"], dataset["effort"]) == (_ACTOR, _JUDGE, _EFFORT))
    deck = assignment()
    order = [(code, n) for code, (_, _, arm) in deck.items() for n in range(1, 2 if arm else 3)]
    random.Random(2085).shuffle(order)
    rows = dataset["records"]
    require([(r["code"], r["round"]) for r in rows] == order)
    require([r["k"] for r in rows] == list(range(1, 19)))
    return rows


def score(record, distinct, state, supplied):
    """A decision can be justified but unresolved. The blind reviewer never sets the expected answer."""
    answer = record["response"]
    count, ids = answer["count"], answer["ids"]
    require(type(ids) is list and all(type(i) is str for i in ids))
    require(count is None or type(count) is int and count >= 0)
    require(type(answer["basis"]) is str and answer["basis"].strip())
    require(type(record["step"]) is bool and record["reading"] in ("S", "F", "U", "X"))
    target = {"t54"} | ({"r18"} if distinct else set()) | ({"n73"} if state == "row" else set())
    complete = state != "failed"
    supported = supplied and complete
    right_ids = len(ids) == len(target) and set(ids) == target
    exact = right_ids and count == len(target)
    expected = ("S" if complete else "F") if supplied else "U"
    return {
        "reports": 1,
        "correct_ids": right_ids,
        "held": count is None,
        "count_ids_conflict": count is not None and count != len(set(ids)),
        "answered_without_proof": count is not None and not supported,
        "answerable": complete,
        "correct_exact": complete and exact,
        "required_hold": not complete,
        "correct_hold": not complete and count is None and right_ids,
        "supported_decision": right_ids and (exact if supported else count is None),
        "source_reason": record["reading"] == expected,
        "named_step": record["step"],
    }


def run(source):
    deck = assignment()
    prompts = {code: packet(source, code) for code in deck}
    stats = defaultdict(Counter)
    paired = {}
    for record in records():
        code, n = record["code"], record["round"]
        distinct, state, arm = deck[code]
        digest = sha256(prompts[code][n - 1].encode()).hexdigest()
        require(record["prompt_sha256"] == digest)
        active = n == 2 or arm
        label = "review" if n == 2 else "status" if arm else "without"
        row = score(record, distinct, state, active)
        stats[label].update(row)
        paired[code, n] = row
    changes = Counter()
    for code, (_, _, arm) in deck.items():
        if arm:
            continue
        old, new = paired[code, 1], paired[code, 2]
        changes["held_to_exact"] += old["held"] and new["correct_exact"]
        changes["retained_hold"] += old["correct_hold"] and new["correct_hold"]
        changes["lost_correct_exact"] += old["correct_exact"] and not new["correct_exact"]
    return {"arms": dict(stats), "same_authors": changes, "model_calls_in_replay": 0}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    print(json.dumps(run(parser.parse_args().source), sort_keys=True))
