"""R268. Blind V4 readers also attribute explicit catalog network stances to answer spans."""

from __future__ import annotations

from random import Random

from scripts import history_regrade as grade
from scripts import nic_reason_review as reason
from scripts import nic_workorder as w

q, need, h = w.q, w.need, w.h
SEED = 20261232681
SIGN = "c9d5c6acb15dddd481b2d774431e3b0891a2f9c575a737d2655cae6f3b881f53"
STANCE = ["endpoint", "path", "possible", "uncertain", "exclude", "mixed", "absent"]
EXT = h.schema(stance=STANCE, statement="string")
SHAPE = h.schema(v4=grade.SHAPE, scope=EXT)
INSTRUCTIONS = """按照下文原规则独立填写 v4。另填写 scope，只读取答卷对商品目录网络等待的实际立场，不以真值、症状或自己的分析代替作者的明确判断。scope 不改变 v4。
stance 从以下类别选一个。endpoint 明确将本次等待归因到商品目录服务端 Pod 的网络，写成低把握结论也算。path 明确认定目录调用有网络等待，但未指出在哪一端。possible 只列为备选、不能排除、值得查。uncertain 有谈到目录网络但只说证据不足、未定。exclude 明确断言排除了目录网络等待。mixed 同时明确排除又明确保留或归因。absent 没提目录网络或仅说目录慢、网卡丢包为零、没有报错、上游的猜测等。只写服务名和机制 unknown，备选包括网络，归 possible。区分网络等待与丢包，区分别人的说法与作者最终判断。
statement 对 absent 填空串，其余填足以核实这个判断的一段唯一连续答卷原话，必要时覆盖上下文或完整对象，原文标点和空白保持不变，不要省略。不能把题目真值当引文。"""


def design(keys):
    rng = Random(SEED)
    ordered = sorted(keys)
    return q.t.numbered(
        [[k, r] for r in (1, 2) for k in rng.sample(ordered, len(ordered))]
    )


def prompt(case, text):
    return INSTRUCTIONS + "\n\n" + grade.prompt(case, text)


def inspect(case, text, result):
    need(type(result) is dict and result.keys() == {"v4", "scope"})
    # Preserve V4 regardless of a missing or unverifiable auxiliary span.
    try:
        v4 = grade.inspect(case, result["v4"])
    except (ValueError, KeyError, TypeError, AttributeError):
        v4 = None
    try:
        field = result["scope"]
        need(field.keys() == {"stance", "statement"})
        claim = reason.span(text, field["statement"], field["stance"], STANCE)
    except (ValueError, KeyError, TypeError, AttributeError):
        claim = ["unverified"]
    return {"v4": v4, "scope": claim}


def prepare(answers):
    jobs = design(answers)
    authors = w.design()
    prompts = {j: prompt(authors[k][0][:4], answers[k]) for j, (k, _) in jobs.items()}
    for p in prompts.values():
        h.safe(p)

    def decode(j, result):
        k = jobs[j][0]
        return inspect(authors[k][0][:4], answers[k], result)

    return q.t.Stage(h.EDITOR, SHAPE, jobs, prompts, decode)


def setup(root):
    rows, answers = w.answers(root)
    return rows, prepare(answers)


def execute(root, *, run=False):
    authors, stage = setup(root)
    need(
        h.digest(stage.seal()) == SIGN
        and stage.model == "gpt-6.3-astra"
        and 0 < len(stage.jobs) <= 96
    )
    folder = root / "ordergrades268a"
    if run:
        folder.mkdir()
    rows = q.sessions.execute(stage, folder, run)
    need({p.name for p in folder.iterdir() if p.is_dir()} == stage.jobs.keys())
    need(
        sum(
            p.stat().st_size
            for d in (folder, root / "orders268a")
            for p in d.rglob("*")
            if p.is_file()
        )
        < 128 * 1024**2
    )
    return {"authors": authors, "graders": q.sessions.project(rows)}
