"""R235. Paired Sol edits on authenticated V4 handoffs. No truth or prior reviewer in prompts."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from random import Random

from scripts import history_form as form
from scripts import log_retry_receipts as rec
from scripts import log_retry_revise as previous
from triage.holmes_io import diagnosis_block

h, need, t, sessions = previous.h, previous.need, previous.t, previous.sessions
old = t.review.first
SEED = 2026123235
ARMS = "ABC"
SIGN = "26e953247b3b87dc8b9e69de6c60d36118745cc83dc66a839a5951238f039237"
PRIOR = "88b4eefb0094d94b641ca4b88687c17a124905c3adf6b20e135aca9e526652b4"
FRESH = "b3a865cbdd82511f2699bf1d4a1f427f2b72a0aaef8a8af8c56d8773d5dc8c78"
ITEM = h.schema(
    index="integer",
    target_quote="string",
    impact_quote="string",
    period=["current", "prior", "mixed", "unclear"],
    link=["target", "different", "none", "unclear"],
    move="boolean",
)
MAPPED = h.schema(items={"type": "array", "items": ITEM})
REQUEST = """先以工单中用户反馈的症状及其采样范围为准，不把同时观察到的其它异常自动当成该症状。结合完整报告，按原顺序核对每个次因，保留对所报症状有贡献的次因，即使贡献很小。其它已发生的影响也要保留证据，必要时转入附记。拿不准时保留并标明不确定。
每个次因填一行 items，index 是计入主因的原编号。target_quote 逐字引用工单「用户反馈：」后面描述本次症状的片段，impact_quote 逐字引用该条 explains 中说明影响的片段。各取连续 5 到 160 个字符，不改标点，不添加省略号。period 填该项所述影响发生在采样时段内 current、此前 prior、两者都有 mixed 或不明确 unclear。link 填当期有证据支持该项对所报症状有贡献 target、只影响了别的症状 different、当期没有影响 none、或证据不足 unclear。move 是你对这一条是否应转附记的决定，布尔值。不要输出主因。"""


def sources(lab: Path, fresh: Path):
    # Reconstruct the old inputs from the signed reports. No R192 response is used.
    archived = old.archive(lab)
    order = old.screen.design(old.screen.archive(lab))
    by_name = {tuple(v[:2]): k for k, v in list(order.items())[:36]}
    for row in h.get(lab / "roster.json"):
        if row["case"] not in old.screen.CASES:
            continue
        for model, name in row["seats"].items():
            folder = lab / "seats" / name
            raw = (folder / "answer.md").read_bytes()
            t.old.verify_bytes(raw, folder / "receipt")
            p = archived[by_name[row["case"], t.old.AUTHORS[model]]]
            p["answer"] = raw.decode("utf-8-sig")
            obj, state = diagnosis_block(p["answer"])
            need(state == "complete" and p["list"] == obj["root_causes"])
            need(old.screen.strip_decision(p["answer"]) == p["body"])
    jobs = t.review.design()
    prompts = {k: t.review.prompt(archived[s], a) for k, (s, a, _) in jobs.items()}
    need(
        h.digest([jobs, prompts]) == t.edit.audit.LOCKS[192]
        and h.digest(archived) == PRIOR
    )
    rec.manifest(fresh)
    current = previous.intake(fresh)
    need(h.digest(current) == FRESH)
    papers = {"H" + s: p for s, p in archived.items()}
    papers.update({"N" + s: p for s, p in current.items()})
    return papers


def packet(paper, arm):
    need(arm in tuple(ARMS))
    original = t.edit.prompt(paper, [], "A")
    if arm == "A":
        return original
    instruction = t.edit.REQUEST
    if arm == "C":
        instruction, tail = instruction.split("move 仅填写")
        need(tail.endswith("空数组。"))
        instruction += form.RULE + "\n" + REQUEST
    else:
        instruction += form.RULE
    need(original.startswith(t.edit.REQUEST + "\n"))
    text = instruction + original[len(t.edit.REQUEST) :]
    h.safe(text)
    return text


def mapped(paper, answer):
    need(
        type(answer) is dict
        and answer.keys() == {"items"}
        and type(answer["items"]) is list
    )
    rows = answer["items"]
    indices = t.edit.secondaries(paper)
    need(len(rows) == len(indices))
    lines = [
        line.split("用户反馈：", 1)[1]
        for line in paper["ticket"].splitlines()
        if "用户反馈：" in line
    ]
    need(len(lines) == 1)
    positions = []
    moves = []
    for index, x in zip(indices, rows, strict=True):
        need(type(x) is dict and x.keys() == ITEM["properties"].keys())
        need(
            type(x["index"]) is int and index == x["index"] and type(x["move"]) is bool
        )
        need(all(x[v] in ITEM["properties"][v]["enum"] for v in ("period", "link")))
        spans = []
        for k, source in [
            ("target_quote", lines[0]),
            ("impact_quote", paper["list"][index - 1]["explains"]),
        ]:
            q = x[k]
            need(type(q) is str and 5 <= len(q) <= 160 and source.count(q) == 1)
            start = source.index(q)
            spans.append([start, start + len(q)])
        positions.append([index, *spans, x["period"], x["link"]])
        if x["move"]:
            moves.append(index)
    return {"move": moves, "quotes": positions}


def evaluate(paper, arm, answer):
    if arm == "C":
        return mapped(paper, answer)
    need(arm in ("A", "B"))
    return {"move": t.edit.inspect(t.edit.secondaries(paper), answer), "quotes": []}


def plan(eligible, *, seed=SEED):
    rng = Random(seed)
    jobs = []
    for rep in (1, 2):
        keys = sorted(k for k, v in eligible.items() if v)
        rng.shuffle(keys)
        for key in keys:
            jobs.extend([key, a, rep] for a in rng.sample(list(ARMS), 3))
    return t.numbered(jobs)


def setup(papers):
    eligible = {s: t.edit.secondaries(p) for s, p in papers.items()}
    jobs = plan(eligible)
    need(len(eligible) == 42 and len(jobs) == 108)
    return packets(papers, jobs)


def packets(papers, jobs):
    prompts = {key: packet(papers[s], arm) for key, (s, arm, _) in jobs.items()}
    shapes = {a: MAPPED if a == "C" else t.edit.SHAPE for a in ARMS}
    seal = h.digest([jobs, prompts, shapes, h.EXECUTOR, "high"])
    return jobs, prompts, shapes, seal


def execute(lab, fresh, base, *, run=False):
    papers = sources(lab, fresh)
    return batch_reviews(papers, setup(papers), base, SIGN, evaluate, 256, run=run)


def batch_reviews(papers, batch, base, sign, decode, cap_mib, *, run=False):
    jobs, prompts, shapes, seal = batch
    need(seal == sign and h.EXECUTOR == "gpt-6.2-sol")
    base = base.resolve()
    if run:
        base.mkdir()
    sessions.lock(
        base / "freeze.json", {"sign": seal, "model": h.EXECUTOR, "effort": "high"}, run
    )

    def one(k):
        s, a, _ = jobs[k]
        d = base / k
        schema = shapes[a]
        msg = prompts[k]
        if run:
            payload = {
                "input": {"prompt": msg, "model": h.EXECUTOR, "effort": "high"},
                "schema": schema,
            }
            sessions.cli._run(d, payload, h.arguments(d, h.EXECUTOR, False))
        return sessions.audit.session(
            d, h.EXECUTOR, schema, msg, lambda x: decode(papers[s], a, x)
        )

    def budget():
        need(
            sum(p.stat().st_size for p in base.rglob("*") if p.is_file())
            < cap_mib * 1024**2
        )

    keys = list(jobs)
    results = {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        for i in range(0, len(keys), 3):
            batch = keys[i : i + 3]
            budget()
            for k, v in zip(batch, pool.map(one, batch), strict=True):
                results[k] = v
                if run:
                    print(k, v["issue"] or "ok", v["time"], flush=True)
    need({p.name for p in base.iterdir() if p.is_dir()} == jobs.keys())
    sessions.lock(base / "summary.json", results, run)
    budget()
    return sessions.project(results)
