"""R332. Compare two encodings of one handoff on exactly the same evidence."""

import re
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from random import Random

from scripts import option_claim as claims
from scripts import option_sessions as a

s, h, need, engine = a.s, a.h, a.need, a.engine
SEED = 202612332
FOLDER = "enum332"
VERSION = "codex-cli 0.180.0-alpha.5.1"
ORIGINS = ("A1", "B1", "A2", "B2")
DOC = s.DOC / "ENUM_ORDER.json"
DIGEST = "ba3d1729a5b99e436fb08ac4ab58f0d0aa3e61d93de98b3809db3e583a80af2c"


def formats(services):
    base = s.schema(services, False)
    a.consent(services, base)
    local = h.schema(service="string", dispatch=["send", "hold"], evidence="string")
    # The command, field order, prompt and all other constraints must stay identical.
    restored = h.schema(service="string", dispatch=["send", "hold"], evidence="string")
    restored["properties"]["service"]["enum"] = services
    need(h.encode(base) == h.encode(restored))
    return {"A": base, "B": local}


def allocation(keys):
    ordered = sorted(keys)
    need(len(ordered) == len(set(ordered)) and len(ordered) % 2 == 0)
    first = ["AB", "BA"] * (len(ordered) // 2)
    Random(SEED).shuffle(first)
    start = dict(zip(ordered, first, strict=True))
    result = {}
    for i in (1, 2):
        order = ordered.copy()
        Random(SEED + i).shuffle(order)
        result[str(i)] = s.layout.numbered(
            [
                [k, arm + str(i)]
                for k in order
                for arm in (start[k] if i == 1 else start[k][::-1])
            ]
        )
    return result


def mark(answer, shape, services):
    fields = s.record(answer, shape)
    supplied = fields["service"]
    need(type(supplied) is str)
    name = supplied if supplied in services else None
    detection = claims.detect(answer["evidence"], supplied, services, services)
    return {
        "service": name,
        "dispatch": fields["dispatch"],
        "sha": fields["sha"],
        "order": list(answer) == list(shape["properties"]),
        "mention": detection["mention"],
        "claim": detection["service"],
    }


class Pair(a.Schedule):
    def decode(self, j, data):
        return mark(
            data,
            self.schemas[self.jobs[j][1]],
            next(iter(self.schemas.values()))["properties"]["service"]["enum"],
        )


def stages(pages, prompts):
    services = next(iter(pages.values()))["services"]
    need(len(services) == 16 and all(p["services"] == services for p in pages.values()))
    forms = formats(services)
    tasks = {}
    for r, jobs in allocation(pages).items():
        schema = {b + r: forms[b] for b in ("A", "B")}
        texts = {j: prompts[k, "extra"] for j, (k, _) in jobs.items()}
        tasks[r] = Pair(jobs, texts, schema)
    return tasks


def design(root):
    source, _, _, prompts = a.prepare(root)
    need(source == a.verified())
    pages = s.inputs()
    tasks = stages(pages, prompts)
    for k, page in pages.items():
        text = prompts[k, "extra"]
        need(h.digest(text) == source["prefixes"][k])
        need(h.encode(page["services"]) in text)
    return {
        "source": a.DIGEST,
        "version": VERSION,
        "seed": SEED,
        "jobs": {r: t.jobs for r, t in tasks.items()},
        "seals": {r: t.seal() for r, t in tasks.items()},
        "services": next(iter(pages.values()))["services"],
    }, tasks


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data["source"] == a.DIGEST)
    need(data["version"] == VERSION and data["seed"] == SEED)
    pages = s.inputs()
    need(data["services"] == next(iter(pages.values()))["services"])
    need(h.encode(data["jobs"]) == h.encode(allocation(pages)))
    forms = formats(data["services"])
    for r, seal in data["seals"].items():
        need(seal["model"] == h.EXECUTOR and seal["effort"] == "high")
        need(seal["shapes"] == {b + r: h.digest(form) for b, form in forms.items()})
        need(seal["shapes"]["A" + r] == a.verified()["seal"]["shapes"]["S"])
    return data


def exhausted(folder):
    # Check transport failures only; arbitrary phrases in model answers are not errors.
    import json

    texts = [(folder / "err.log").read_text(encoding="utf8", errors="replace")]
    for line in (folder / "events.jsonl").read_bytes().splitlines():
        try:
            ev = json.loads(line)
        except (ValueError, UnicodeError):
            continue
        if isinstance(ev, dict) and ev.get("type") in ("turn.failed", "error"):
            texts.append(str(ev.get("error", ev.get("message", ""))))
    return bool(
        re.search(
            r"(?i)insufficient[_ ]quota|quota (?:exhausted|exceeded)|usage[_ ]limit|out of credits|credit balance|额度不足",
            "\n".join(texts),
        )
    )


def play(task, folder, run):
    """Use the same audit for model pairs and blinded batches. Never repeat a sent job."""
    folder = folder.resolve()
    if run:
        version = subprocess.check_output(
            ["codex", "--version"], text=True, timeout=15
        ).strip()
        need(version == VERSION)
        folder.mkdir(parents=True, exist_ok=True)
    engine.lock(folder / "freeze.json", task.seal(), run)
    stopped = threading.Event()
    gate = threading.Lock()
    next_at = 0.0

    def receive(j):
        nonlocal next_at
        prompt = task.prompts[j]
        h.safe(prompt)
        shape = task.schemas[task.jobs[j][1]] if isinstance(task, Pair) else task.schema
        d = folder / j
        if run and not d.exists():
            with gate:
                time.sleep(max(0, next_at - time.monotonic()))
                if stopped.is_set():
                    raise RuntimeError("quota or storage limit reached")
                next_at = time.monotonic() + 5.1
            args = {
                "schema": shape,
                "input": {"model": task.model, "effort": "high", "prompt": prompt},
            }
            engine.cli._run(d, args, h.arguments(d, task.model, False))
        a.exact(d, shape)
        entry = engine.audit.session(
            d, task.model, shape, prompt, lambda ans: task.decode(j, ans)
        )
        if run:
            if entry["issue"] and exhausted(d):
                stopped.set()
            if int(j) % 20 == 0 or j == next(iter(task.jobs)):
                size = sum(
                    f.stat().st_size for f in folder.parent.rglob("*") if f.is_file()
                )
                if size >= 256 * 1024**2:
                    stopped.set()
        return entry

    with ThreadPoolExecutor(max_workers=2) as pool:
        rows = dict(zip(task.jobs, pool.map(receive, task.jobs), strict=True))
    engine.lock(folder / "summary.json", rows, run)
    raw = s.engine.old.audit.readback(task, folder, rows)
    return {
        "seal": task.seal(),
        "jobs": task.jobs,
        "records": engine.project(rows),
    }, raw


def wave(root, number, *, run=False):
    lock, tasks = design(root)
    need(lock == verified() and number in ("1", "2"))
    task = tasks[number]
    folder = root / FOLDER
    if number == "2" and run:
        earlier, _ = play(tasks["1"], folder / "1", False)
        need(
            all(
                not x["issue"] or not exhausted(folder / "1" / j)
                for j, x in earlier["records"].items()
            )
        )
        usage = [x["usage"] for x in earlier["records"].values() if x["usage"]]
        need(sum(v[0] for v in usage) <= 3600000 and sum(v[1] for v in usage) <= 65000)
    return play(task, folder / number, run)
