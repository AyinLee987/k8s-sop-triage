"""R314. Recover a success-only count without relaxing the historical failed-window rule."""

from __future__ import annotations

from copy import deepcopy
from random import Random

from scripts import selective_probe_score as prior
from scripts import ticket_probe_window as window

s = prior.sessions
h, need = s.h, s.need
q = s.base
CASE = "FL08"
SEED = 202612314
ARMS = ("C", "D", "E", "F")
ROUNDS = 6
NOTE = "status 为 failed 表示窗口内有失败检查。该行慢次数若为空，表示出现失败时交接表未展示该项。若有数值，其分母是 success，失败不计入慢次数。"
INPUT = "e5e7432de7581934ce3d679c4dfe9e7cd11d6454496929c4a0233bc2af0cc929"
MEASUREMENT = "28406ea57379406eda348c4507f5a4f9638219987a4b346e31108150de4ef382"
DOC = prior.DOC.with_name("PROBE_SUCCESS_INPUT.json")


def count(raw, row):
    """A failure is not in the latency histogram. An unknown is, so reject unknown deltas."""
    need(row["status"] in ("ok", "failed"))
    need(row["success"] >= 4 and row["unknown"] == 0)
    first, last = raw["start"]["data"], raw["end"]["data"]

    def select(page):
        (value,) = [
            v
            for v in page["rows"]
            if (v["service"], v["container"]) == (row["service"], row["container"])
        ]
        return value

    a, b = select(first), select(last)
    need(first["node"] == last["node"])
    need(window.compare(first, last) == raw["projection"] and row in raw["projection"])
    x = window.probe.compare(a["sample"], b["sample"])
    need(x["reason"] == ("failed" if row["failed"] else ""))
    need(all(row[k] == x[k] for k in window.FIELDS))
    need(x["count"] == x["inf"] == x["success"] and x["slow"] == x["count"] - x["le"])
    if row["status"] == "ok":
        need(x["valid"] and row["slow"] == x["slow"])
    else:
        need(not x["valid"] and row["failed"] > 0 and row["slow"] is None)
    return {k: x[k] for k in (*window.FIELDS, "count", "le", "inf", "slow")}


def restored(raw, row, seal):
    """The old projection deliberately did not bind the hidden bucket."""
    need(h.digest(raw) == seal)
    return count(raw, row)


def inputs(root):
    folder = root / s.FRESH
    papers = s.audit.complete(folder)
    need(s.freeze(papers) == prior.load_inputs())
    output = []
    ok = 0
    for row in s.audit.receipt(folder):
        case = row["case"]
        raw = h.get(folder / row["slot"] / "measure.json")
        need(raw["projection"] == papers[case]["probe"]["rows"])
        for pos, entry in enumerate(raw["projection"], 1):
            if entry["status"] == "ok":
                count(raw, entry)
                ok += 1
            elif entry["status"] == "failed":
                output.append(
                    {
                        "case": case,
                        "index": pos,
                        "service": entry["service"],
                        "counter": restored(raw, entry, MEASUREMENT),
                    }
                )
    need(ok == 64 and len(output) == 1)
    changed = output[0]
    need(changed["case"] == CASE and changed["service"] == "recommendationservice")
    need(changed["counter"]["success"] == 34 and changed["counter"]["failed"] == 1)
    return papers[CASE], {"checked": ok, "recovered": changed}


def variant(paper, proof, arm):
    need(arm in ARMS)
    k = proof["index"] - 1
    need(0 <= k < len(paper["probe"]["rows"]))
    base = q.prompt(paper, "C")
    altered = deepcopy(paper)
    selected = altered["probe"]["rows"][k]
    need(
        selected["service"] == proof["service"]
        and selected["status"] == "failed"
        and selected["slow"] is None
    )
    data = proof["counter"]
    need(data["unknown"] == 0 and data["success"] >= 4 and data["failed"] > 0)
    need(
        data["inf"] == data["count"] == data["success"]
        and data["slow"] == data["count"] - data["le"]
        and 0 <= data["slow"] <= data["count"]
    )
    need(all(selected[z] == data[z] for z in window.FIELDS))
    if arm in ("D", "F"):
        selected["slow"] = data["slow"]
    text = q.prompt(altered, "C")
    if arm in ("E", "F"):
        need(text.count(q.LEGEND) == 1)
        text = text.replace(q.LEGEND, q.LEGEND + NOTE)
    need((arm == "C") == (text == base))
    h.safe(text)
    return text


def reviews(paper, meta):
    order = Random(SEED)
    jobs = q.t.numbered(
        [[a, i] for i in range(1, ROUNDS + 1) for a in order.sample(ARMS, len(ARMS))]
    )
    variants = {a: variant(paper, meta["recovered"], a) for a in ARMS}
    need(len(set(variants.values())) == 4)
    return q.t.Stage(
        h.EXECUTOR,
        q.SHAPE,
        jobs,
        {j: variants[a] for j, (a, _) in jobs.items()},
        lambda _, x: q.inspect(paper, "C", x),
    )


def freeze(root):
    paper, meta = inputs(root)
    stage = reviews(paper, meta)
    need(s.rule() == s.RULE)
    return {
        **meta,
        "source": prior.LOCK_DIGEST,
        "rule": s.RULE,
        "schedule": stage.jobs,
        "inputs": h.digest(stage.seal()),
        "grade_seed": SEED + 1,
    }


def fixed():
    meta = h.get(DOC)
    need(
        h.digest(meta) == INPUT
        and meta["source"] == prior.LOCK_DIGEST
        and meta["rule"] == s.rule() == s.RULE
    )
    return meta


def disk(root):
    size = sum(
        f.stat().st_size for f in (root / "success314").rglob("*") if f.is_file()
    )
    need(size < 128 * 1024**2)
    return size


def review(root, *, run=False):
    disk(root)
    paper, meta = inputs(root)
    stage = reviews(paper, meta)
    record = fixed()
    need(meta["recovered"] == record["recovered"] and stage.jobs == record["schedule"])
    need(h.digest(stage.seal()) == record["inputs"])
    folder = root / "success314"
    if run:
        folder.mkdir(exist_ok=True)
    output, rows = s.session(stage, folder / "reviews", run=run)
    answers = {("original", 1): paper["answer"]}
    answers.update({job: x["report"] for job, x in output.items()})
    disk(root)
    return rows, answers


def grades(answers):
    order = Random(SEED + 1)
    roster = sorted(answers)
    need(("original", 1) in answers and len(answers) <= 25)
    jobs = q.t.numbered(
        [[*job, i] for i in (1, 2) for job in order.sample(roster, len(roster))]
    )
    texts = {j: q.grade.prompt(CASE, answers[a, r]) for j, (a, r, _) in jobs.items()}
    return q.t.Stage(
        h.EDITOR, q.grade.SHAPE, jobs, texts, lambda _, v: q.grade.inspect(CASE, v)
    )


def execute(root, *, run=False):
    rows, answers = review(root)
    stage = grades(answers)
    _, scores = s.session(stage, root / "success314" / "grades", run=run)
    disk(root)
    return {
        "reviews": rows,
        "grade_digest": h.digest(stage.seal()),
        "jobs": stage.jobs,
        "grades": scores,
    }
