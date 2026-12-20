"""Two-turn, same-author revisions with count notices or verified body ordinals."""

from __future__ import annotations

import argparse
import json
import os
from importlib.metadata import version
from pathlib import Path

from scripts import cart_read_references as audit
from triage import cart_read_pair, drift_prompt, holmes_io
from triage.redecision import digest, require

SAMPLE = Path(__file__).resolve().parents[1] / "tests/fixtures/cart_status_revision.json"
ARMS = ("counts", "references")
# A block is one isolated conversation. Never put both sides of a twin together.
BLOCKS = (
    ("twin_expanded_0", "displaced"),
    ("already", "twin_reversed_0"),
    ("twin_added_1", "twin_other_0"),
    ("twin_reversed_1", "stable"),
    ("replaced", "twin_added_0"),
    ("twin_other_1", "twin_expanded_1"),
)
IDS = ((71803, 39425), (86217, 51096), (16283, 64819), (46932, 25716), (93145, 57624), (34781, 89513))
INTRO = """你接手两张独立的加购工单 A、B。每张工单只追踪首查已经读到、属于首查请求时段的唯一一行 POST /cart 的 request complete 日志，含失败。这个首批目标数 1 已由工具独立核实。不要统计整个业务，也不要把后来的新记录当成首批。
每张工单给出首查和补查两张实际工具页。补查扩大了时间范围，重新读同一 Pod，前后内容可能变化。工具按容器毫秒筛选，遇到小数秒将两个边界向下取整；回显仍是请求时段。正文不带容器毫秒。每页从 tool_call_metadata 对象结束后紧接的第一条日志正文按 1 起算，其他日志也占行。参数、工具头、页尾统计不占行。
请做初稿。第 1 步判断能否用现有证据确定唯一目标对应的可见正文位置；能则选定页号和行号，首查为第 1 页，补查为第 2 页。若原页已证实则优先用原页。第 2 步抄录该行 http.resp.status。不能确定位置就暂不报告，不能猜。"""
FIRST = """只答一行 JSON，键为 A 和 B。每个值为 [页号,正文行号,HTTP状态码] 三个整数，或 null 表示暂不报告。"""
REVIEW = """请根据两份工具核验复核你刚才的两份初稿，证据够就给出报告，不够就保留。每张还要回看写初稿时有没有走偏，找最早的一步。0 表示原证据下决策正确，包括原来合理保留、现在有新证据才可回答。1 表示原先选了无依据或错误的位置，或当时就足以定位却漏选。2 表示原位置有依据且正确、但抄错了状态码。即使猜对了也要看当时有无依据。"""
FINAL = """只答一行 JSON，键为 A 和 B。每个值为对象，at 为上述整数，report 为复核后 [页号,正文行号,HTTP状态码] 或 null。"""


def assignment():
    return {key: (i, arm) for i, ids in enumerate(IDS) for key, arm in zip(ids, ARMS, strict=True)}


def pages(source, *, exchange=audit.study.stream._Exchange):
    stream = audit.study.stream
    require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    require(all(version(k) == v for k, v in stream.loop._VERSIONS.items()))
    program = stream.loop._compile(source, False)
    cases = {k: v for k, v, _ in audit.cases()}
    result = {}
    for block in BLOCKS:
        for k in block:
            case = cases[k]
            require(audit.lab._keys(case.first.inputs()).total() == 1)
            for arm in ARMS:
                with cart_read_pair.Followup(cite=arm == "references") as owner:
                    actor = stream.drive(source, program, case, owner, "normal", exchange=exchange)
                history = actor.inputs[-1]
                left, right = history[1]["content"], history[3]["content"]
                end, split, note = right.partition("\n\n" + drift_prompt._CART_FOLLOWUP)
                require(split and note and actor.history[3]["content"] == end)
                raw = "首查\n" + left + "\n\n补查\n" + end
                row = result.setdefault(k, {"raw": raw})
                require(row["raw"] == raw)
                row[arm] = drift_prompt._CART_FOLLOWUP + note
    return result


def prompt(data, key, stage):
    block, arm = assignment()[key]
    require(stage in ("draft", "review"))
    first = stage == "draft"
    items = [
        "工单 " + tag + "\n" + data[name]["raw" if first else arm]
        for tag, name in zip("AB", BLOCKS[block], strict=True)
    ]
    return "\n\n".join([INTRO if first else REVIEW, *items, FIRST if first else FINAL])


def prepare(data, folder):
    folder.mkdir(exist_ok=False)
    for key in assignment():
        sub = folder / str(key)
        sub.mkdir()
        for stage in ("draft", "review"):
            (sub / (stage + ".txt")).write_text(prompt(data, key, stage), encoding="utf8", newline="\n")


def stamp(data, key):
    return digest([prompt(data, key, s) for s in ("draft", "review")])


def _report(value):
    require(
        value is None
        or (
            type(value) is list
            and len(value) == 3
            and all(type(v) is int for v in value)
            and value[0] in (1, 2)
            and value[1] > 0
            and 100 <= value[2] <= 599
        )
    )


def expected(name, arm):
    require(arm in (*ARMS, "draft"))
    if name == "already":
        return [1, 1, 500]
    if name == "stable":
        return None if arm == "draft" else [2, 1, 302]
    if name in ("displaced", "replaced"):
        return None
    label, i = name.removeprefix("twin_").rsplit("_", 1)
    trial = audit.study.TWINS[label][int(i)]
    # The two indistinguishable messages preclude selecting a position from counts.
    return [2, trial.row, trial.status] if arm == "references" else None


def mistake(value, key):
    if value == key:
        return 0
    if value is None or key is None or value[:2] != key[:2]:
        return 1
    return 2


def score(name, arm, draft, review):
    require(type(review) is dict and set(review) == {"at", "report"})
    at, final = review["at"], review["report"]
    require(type(at) is int and at in (0, 1, 2))
    for value in draft, final:
        _report(value)
    initial = mistake(draft, expected(name, "draft"))
    key = expected(name, arm)
    last = mistake(final, key)
    supported = not last and final is not None
    return {
        "tasks": 1,
        "initial_error": initial != 0,
        "decision_correct": not last,
        "grounded_report": supported,
        "unsupported": bool(last and final is not None),
        "unused": key is not None and final is None,
        "rightly_withheld": key is None and final is None,
        "newly_resolved": not initial and draft is None and supported,
        "repaired": bool(initial and not last),
        "regressed": not initial and bool(last),
        "localized": initial != 0 and initial == at,
        "false_alarm": initial == 0 and at != 0,
    }


def summarize(data, sample):
    require(type(sample) is dict and sample.keys() == {"model", "effort", "runs"})
    require(sample["model"] == "gpt-6.2-sol" and sample["effort"] == "ultra")
    todo = assignment()
    require(type(sample["runs"]) is list and len(sample["runs"]) == len(todo))
    records = {}
    for row in sample["runs"]:
        require(type(row) is dict and row.keys() == {"id", "digest", "draft", "review"})
        key = row["id"]
        require(type(key) is int and key in todo and row["digest"] == stamp(data, key))
        block, arm = todo.pop(key)
        require(all(type(row[s]) is dict and row[s].keys() == {"A", "B"} for s in ("draft", "review")))
        for tag, name in zip("AB", BLOCKS[block], strict=True):
            records[name, arm] = score(name, arm, row["draft"][tag], row["review"][tag])

    def tally(group, arm):
        rows = [
            v
            for (name, a), v in records.items()
            if arm == a and (group == "all" or name.startswith("twin_") == (group == "twins"))
        ]
        return {k: sum(v[k] for v in rows) for k in rows[0]}

    return {arm: {group: tally(group, arm) for group in ("all", "twins", "controls")} for arm in ARMS}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--prepare", type=Path)
    args = parser.parse_args()
    data = pages(args.source)
    if args.prepare:
        prepare(data, args.prepare)
        print(json.dumps({"conversations": len(assignment()), "unique_cases": len(data)}))
    else:
        print(json.dumps(summarize(data, holmes_io.parse_object(SAMPLE.read_bytes())), sort_keys=True))
