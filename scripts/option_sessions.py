"""R330. Reuse identical evidence on both sides and audit the emitted field order."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from random import Random

from scripts import queue_sessions as s

h, need, engine = s.h, s.need, s.engine.engine
SEED = 202612330
FOLDER = "options330"
ARMS = ("S", "E")
ORIGINS = ("first", *s.BRANCHES, *ARMS)
DOC = s.DOC / "OPTION_ORDER.json"
DIGEST = "d7999a95d4b775be30acf738a31f30b98fe3313c4fddd4bd45f98f58a3b70b10"


def formats(services):
    usual = s.schema(services, False)
    other = h.schema(evidence="string", dispatch=["send", "hold"], service=services)
    need(
        usual["properties"] == other["properties"]
        and usual["required"] == other["required"][::-1]
    )
    return {"S": usual, "E": other}


def allocation(keys):
    rng = Random(SEED + 1)
    order = sorted(keys)
    rng.shuffle(order)
    labels = [ARMS, ARMS[::-1]] * (len(order) // 2)
    need(len(labels) == len(order) and len(order) == len(set(keys)))
    rng.shuffle(labels)
    return s.layout.numbered(
        [[k, b] for k, arms in zip(order, labels, strict=True) for b in arms]
    )


def exact(folder, shape):
    need(h.digest(h.get(folder / "schema.json")) == h.digest(shape))


def consent(services, shape):
    need(
        services == sorted(set(services))
        and shape["properties"]["service"]["enum"] == services
    )


def mark(data, shape):
    fields = s.record(data, shape)
    return {k: fields[k] for k in ("service", "dispatch", "sha")} | {
        "order": list(data) == list(shape["properties"])
    }


def historical(root, pages):
    """Verify the two prior schedules and read back all submitted replies without labels."""
    folder = root / s.FOLDER
    plan = s.verified()
    task = s.stage(pages)
    first, registered = s.play(task, folder / "first", False)
    need(first == plan["first"] and len(registered) == len(pages))
    last = s.stage(pages, registered)
    need(last.seal() == plan["continuation"] and last.jobs == plan["order"])
    second, outputs = s.play(last, folder / "second", False)
    need(
        h.digest(second)
        == "d2d2c857304e893b3ad738f53c7989c5fa389bb5ffa798a6de7d87106b1f6066"
    )
    need(len(outputs) == 2 * len(pages))
    originals = {}
    prompts = {}
    for phase, stage, answers in (
        ("first", task, registered),
        ("second", last, outputs),
    ):
        for j, key in stage.jobs.items():
            case = key[0]
            arm = "first" if len(key) == 1 else key[1]
            consent(pages[case]["services"], stage.schema)
            exact(folder / phase / j, stage.schema)
            originals[case, arm] = answers[tuple(key)]
            prompts[case, arm] = stage.prompts[j]
    return originals, prompts, h.digest(second)


@dataclass
class Schedule:
    jobs: dict
    prompts: dict
    schemas: dict
    model: str = h.EXECUTOR

    def decode(self, j, data):
        return mark(data, self.schemas[self.jobs[j][1]])

    def seal(self):
        need(self.model == "gpt-6.2-sol")
        need(set(self.jobs) == set(self.prompts))
        return {
            "model": self.model,
            "effort": "high",
            "sign": h.digest([self.jobs, self.prompts]),
            "shapes": {k: h.digest(v) for k, v in self.schemas.items()},
        }


def pair(pages, prompts):
    forms = formats(next(iter(pages.values()))["services"])
    jobs = allocation(pages)
    packet = {}
    for j, (case, arm) in jobs.items():
        consent(pages[case]["services"], forms[arm])
        packet[j] = prompts[case, "extra"]
    return Schedule(jobs, packet, forms)


def prepare(root):
    pages = s.inputs()
    originals, prompts, source = historical(root, pages)
    task = pair(pages, prompts)
    lock = {
        "evidence": s.INPUT,
        "registration": s.DIGEST,
        "prior": source,
        "jobs": task.jobs,
        "prefixes": {k: h.digest(prompts[k, "extra"]) for k in pages},
        "seal": task.seal(),
    }
    return lock, task, originals, prompts


def verified():
    doc = h.get(DOC)
    pages = s.inputs()
    need(
        h.digest(doc) == DIGEST
        and doc["evidence"] == s.INPUT
        and doc["registration"] == s.DIGEST
    )
    need(doc["jobs"] == allocation(pages) and set(doc["prefixes"]) == set(pages))
    return doc


def play_pair(task, folder, run):
    """One launch queue for the two schemas, with the same readback as R329."""
    need(len(task.jobs) == 2 * s.source.N)
    if run:
        folder.mkdir(exist_ok=True)
    engine.lock(folder / "freeze.json", task.seal(), run)
    gate = threading.Lock()
    next_at = 0.0

    def receive(j):
        nonlocal next_at
        d = folder / j
        prompt = task.prompts[j]
        h.safe(prompt)
        shape = task.schemas[task.jobs[j][1]]
        if run and not d.exists():
            with gate:
                time.sleep(max(0, next_at - time.monotonic()))
                next_at = time.monotonic() + 5.1
            args = {
                "schema": shape,
                "input": {"prompt": prompt, "model": task.model, "effort": "high"},
            }
            engine.cli._run(d, args, h.arguments(d, task.model, False))
        exact(d, shape)
        return engine.audit.session(
            d, task.model, shape, prompt, lambda data: task.decode(j, data)
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        rows = dict(zip(task.jobs, pool.map(receive, task.jobs), strict=True))
    engine.lock(folder / "summary.json", rows, run)
    raw = s.engine.old.audit.readback(task, folder, rows)
    return {
        "seal": task.seal(),
        "jobs": task.jobs,
        "records": engine.project(rows),
    }, raw


def sample(root, *, run=False):
    lock, task, raw, prompts = prepare(root)
    need(lock == verified())
    folder = root / FOLDER
    if run:
        folder.mkdir(exist_ok=True)
    part, new = play_pair(task, folder / "order", run)
    for case, arm in task.jobs.values():
        raw[case, arm] = new.get((case, arm))
        prompts[case, arm] = prompts[case, "extra"]
    need(len(raw) == len(prompts) == 5 * s.source.N)
    return part, raw, prompts
