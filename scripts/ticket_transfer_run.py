"""Blind serial decisions and matched replay on RE2-TT."""

import re
from statistics import median

from scripts import held_choice_result as runner
from scripts import ticket_transfer as t

h, need, s = t.h, t.need, t.queue
FOLDER = "transfer386"
DOC = t.DOC.with_name("TICKET_TRANSFER_RUN.json")
DIGEST = "59b642830d3db993323f3a10a8f99a04ff55efddd0dfa91afc1d2bfb8076915b"


def pages():
    data = t.verified()
    need(data["ready"] and h.EXECUTOR == "gpt-6.2-sol")
    return {k: p for k, p in data["pages"].items() if p["eligible"]}


def stage(registered=None):
    task = s.stage(pages(), registered)
    for j, text in task.prompts.items():
        need(text.count("在线商店") == 1)
        text = text.replace("在线商店", "在线购票系统")
        need(
            not re.search(
                r"re2tt_|t[0-9]{3}\b|\.parquet|inject_time|root_cause",
                text,
                re.IGNORECASE,
            )
        )
        h.safe(text)
        task.prompts[j] = text
    return task


def play(task, folder, run):
    if run:
        folder.mkdir(parents=True, exist_ok=False)
    runner.s.lock(folder / "freeze.json", task.seal(), run)
    rows = {}
    for j, text in task.prompts.items():
        path = folder / j
        if run:
            runner.s.cli._run(
                path,
                {
                    "schema": task.schema,
                    "input": {"prompt": text, "model": task.model, "effort": "high"},
                },
                h.arguments(path, task.model, False),
            )
        rows[j] = runner.s.audit.session(
            path, task.model, task.schema, text, lambda v, slot=j: task.decode(slot, v)
        )
    raw = s.engine.old.audit.readback(task, folder, rows)
    result = {
        "jobs": task.jobs,
        "seal": task.seal(),
        "records": {
            j: {field: r[field] for field in ("issue", "time", "marks", "usage")}
            for j, r in rows.items()
        },
    }
    runner.s.lock(folder / "summary.json", result, run)
    return result, raw


def collect(root, run=False):
    base = root / FOLDER
    first, raw = play(stage(), base / "first", run)
    need(raw)
    second, _ = play(stage(raw), base / "review", run)
    return {"input": t.DIGEST, "first": first, "review": second}


def decode(data):
    p = pages()
    names = next(iter(p.values()))["services"]
    need(data["input"] == t.DIGEST and data["first"]["seal"] == stage().seal())
    first = s.unpack(data["first"], names, [(k,) for k in p], True)
    review = s.unpack(
        data["review"], names, [(k, b) for (k,) in first for b in s.BRANCHES], False
    )
    ans = {
        k: {"first": first.get((k,)), **{b: review.get((k, b)) for b in s.BRANCHES}}
        for k in p
    }
    records = [
        v for part in ("first", "review") for v in data[part]["records"].values()
    ]
    need(all(v["time"] >= 0 for v in records))
    counts = [v["usage"] for v in records if v["usage"] is not None]
    usage = {
        "n": len(records),
        "valid": sum(not v["issue"] for v in records),
        "costed": len(counts),
        "tokens": [sum(u[i] for u in counts) for i in range(3)],
        "median_seconds": median(r["time"] for r in records),
    }
    return ans, usage


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    return decode(data)
