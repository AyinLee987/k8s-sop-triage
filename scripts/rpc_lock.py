"""R337. Recreate private inputs independently from the digest and public decisions."""

import re

from scripts import option_feedback as audit
from scripts import rpc_logs as logs
from scripts import rpc_sessions as r

h, need = r.h, r.need
DOC = r.s.DOC / "RPC_PLAN.json"
FIRST = r.s.DOC / "RPC_REGISTERED.json"
DIGEST = "a621b8dcf692d6cf26143b95fc63dc64ec1891ec64855a85f88dfc2ecf8307f1"
FIRST_DIGEST = "a0f53832c5c07a211e03f4a9dc79a8765b1a4e648c6e956477b2146c3b06eece"


def prepare():
    names, tables = r.data.prepare()
    meta = logs.verified()
    need(tables.keys() == meta.keys())
    extra = {k: x["services"] for k, x in meta.items()}
    simple = {k: r.data.simple(row["T"], names, extra[k]) for k, row in tables.items()}
    task = r.task(names, tables)
    return {
        "logs": logs.DIGEST,
        "traces": r.data.status_archive.DIGEST,
        "seed": r.data.SEED,
        "version": r.engine.VERSION,
        "names": names,
        "rules": simple,
        "jobs": task.jobs,
        "seal": task.seal(),
    }, task


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and h.encode(obj) == h.encode(prepare()[0]))
    return obj


def read(packet, jobs, seal, names):
    part, seconds = packet["part"], packet["seconds"]
    need(h.encode(part["jobs"]) == h.encode(jobs) and seal == part["seal"])
    need(
        list(seconds) == list(jobs)
        and all(isinstance(x, (int, float)) and 0 <= x for x in seconds.values())
    )
    fmt = r.s.schema(names, False)
    need(
        seal["model"] == h.EXECUTOR
        and seal["effort"] == "high"
        and seal["shape"] == h.digest(fmt)
    )
    result = {}
    for key, record in audit.marks(part):
        key = tuple(key)
        need(key not in result)
        if record is not None:
            need(
                set(record) == {"service", "dispatch", "sha"}
                and re.fullmatch("[a-f0-9]{64}", record["sha"])
            )
            need(record["service"] in names and record["dispatch"] in ("send", "hold"))
        result[key] = record
    return result


def start(root, *, run=False):
    plan, task = prepare()
    need(h.digest(plan) == DIGEST and plan == h.get(DOC))
    return r.read(task, root / r.FOLDER / "first", run)


def freeze(root):
    initial, raw = start(root)
    plan = h.get(DOC)
    rows = read(initial, plan["jobs"], plan["seal"], plan["names"])
    need(set(raw) == {key for key, value in rows.items() if value is not None} and raw)
    names, tables = r.data.prepare()
    extra = {k: v["services"] for k, v in logs.verified().items()}
    next_task = r.task(names, tables, raw, extra)
    return {
        "order": DIGEST,
        "first": initial,
        "jobs": next_task.jobs,
        "seal": next_task.seal(),
    }, next_task


def registered():
    obj = h.get(FIRST)
    need(h.digest(obj) == FIRST_DIGEST and obj["order"] == DIGEST)
    plan = verified()
    rows = read(obj["first"], plan["jobs"], plan["seal"], plan["names"])
    need(
        h.encode(obj["jobs"])
        == h.encode(r.jobs([key for key, row in rows.items() if row], True))
    )
    return obj, rows


def finish(root, *, run=False):
    saved, task = freeze(root)
    need(h.digest(saved) == FIRST_DIGEST and saved == h.get(FIRST))
    folder = root / r.FOLDER
    if run:
        r.check_budget(saved["first"], folder / "first")
    data, raw = r.read(task, folder / "review", run)
    need(
        set(raw)
        == {tuple(key) for key, z in audit.marks(data["part"]) if z is not None}
    )
    return data
