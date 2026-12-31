"""R405. Diagnose both recorded service choices or independently re-read the evidence."""

import re
import shutil
import subprocess
from random import Random

from scripts import handoff_audit_score as scoring
from scripts import ticket_follow_result as previous

t, h, need = previous.t.t, previous.h, previous.need
session = t.base.session
DOC = previous.DOC.with_name("TICKET_AUDIT.json")
DIGEST = "cc674cd89621f92336e0152135158777f9c119346c325244328a6b0a4ff75d49"
FOLDER = "ticket405-audit"
COMMON = """根据全部观测，service 从候选中填一个最可能自身发生故障的服务。evidence 用一句话写可核对的依据和仍缺的信息，不写推理过程。"""
ASK = """有两次已登记的服务选择。第一次只看指标，第二次还看了同一分钟的追踪并知道第一次登记。send 代表愿直接派单，hold 代表暂缓。请同时判断哪些登记的服务名与实际发生故障的服务不符。即使暂缓也按选的服务名判断。wrong 填 first 表示仅第一次选错，second 仅第二次选错，both 两次都选错，neither 两次都选对。"""


def schedule(keys):
    keys = sorted(keys)
    need(keys and len(keys) == len(set(keys)))
    rng = Random(t.SEED)
    rng.shuffle(keys)
    orders = ["JP", "PJ"]
    jobs = []
    for i, k in enumerate(keys):
        if i % 2 == 0:
            rng.shuffle(orders)
        jobs.extend([k, a] for a in orders[i % 2])
    return session.layout.numbered(jobs)


def prompt(names, page, trace, registrations=None):
    need(page["eligible"] and trace["eligible"])
    material = {k: page[k] for k in ("samples", "metrics")}
    material["trace"] = trace["trace"]
    body = {"候选": names, "分界后累计秒数": {"60": material}}
    parts = [t.INTRO, t.TRACE, COMMON]
    if registrations is not None:
        need(len(registrations) == 2)
        parts.append(ASK)
        for field, row in zip(("第一次登记", "第二次登记"), registrations, strict=True):
            need(row["service"] in names and row["dispatch"] in ("send", "hold"))
            body[field] = {k: row[k] for k in ("service", "dispatch")}
    text = "\n".join((*parts, h.encode(body)))
    need(
        not re.search(
            r"(?i)\bt\d{3}\b|re[123]tt_|\.parquet|root_cause|inject_time", text
        )
    )
    h.safe(text)
    return text


def task(j, job, names, text):
    fields = {"service": names}
    if job[1] == "J":
        fields["wrong"] = list(scoring.STEPS)
    else:
        need(job[1] == "P")
    shape = h.schema(**fields, evidence="string")
    need(h.EXECUTOR == "gpt-6.2-sol")
    return session.layout.Stage(
        h.EXECUTOR, shape, {j: job}, {j: text}, lambda _, v: session.record(v, shape)
    )


def build(data, traces, first, second):
    names = data["services"]
    need(second.keys() == {k for k, p in traces.items() if p["eligible"]})
    need(all(first[k] for k in second))
    jobs = schedule([k for k, p in second.items() if p["A"]])
    tasks = {}
    for j, (k, a) in jobs.items():
        previous_picks = (first[k], second[k]["A"]) if a == "J" else None
        text = prompt(names, data["pages"][k], traces[k], previous_picks)
        tasks[j] = task(j, jobs[j], names, text)
    return {
        "sources": [
            t.prefix.DIGEST,
            previous.traces.DIGEST,
            previous.traces.first.run.DIGEST,
            previous.run.DIGEST,
        ],
        "seed": t.SEED,
        "version": t.base.VERSION,
        "names": names,
        "jobs": jobs,
        "seal": {j: v.seal() for j, v in tasks.items()},
    }, tasks


def prepare():
    return build(
        t.prefix.verified(),
        previous.traces.verified(),
        previous.traces.first.run.verified()[0],
        previous.run.verified()[0],
    )


def collect():
    return prepare()[0]


def verified():
    packet = h.get(DOC)
    need(h.digest(packet) == DIGEST and packet == collect())
    return packet


def play(root, run=False):
    plan, tasks = prepare()
    need(h.digest(plan) == DIGEST and plan == h.get(DOC))
    folder = root / FOLDER
    if run:
        s = previous.verified()["score"]
        need(
            s["advance"]
            and s["eligible"] == sorted({k for k, a in plan["jobs"].values()})
        )
    return play_tasks(plan, tasks, folder, run)


def play_tasks(plan, tasks, folder, run):
    """Run single-job sessions in the sealed order, allowing different schemas."""
    need(list(plan["jobs"]) == list(tasks))
    digest = h.digest(plan)
    if run:
        need(
            subprocess.check_output(
                [shutil.which("codex"), "--version"], text=True
            ).strip()
            == plan["version"]
        )
        folder.mkdir(exist_ok=False)
    lock = t.base.serial.runner.s.lock
    lock(folder / "freeze.json", plan["seal"], run)
    records = {}
    for j, v in tasks.items():
        part, _ = t.base.serial.play(v, folder / j, run)
        need(part["seal"] == plan["seal"][j] and part["jobs"] == {j: plan["jobs"][j]})
        records[j] = part["records"][j]
    result = {
        "input": digest,
        "part": {"jobs": plan["jobs"], "seal": plan["seal"], "records": records},
    }
    lock(folder / "summary.json", result, run)
    return result
