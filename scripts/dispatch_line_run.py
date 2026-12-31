"""R430. Audit matched model reads of identical inputs without exposing labels."""

import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

from scripts import dispatch_lines as plan

h, need, engine = plan.h, plan.need, plan.engine
DOC = plan.DOC.with_name("DISPATCH_LINE_RUN.json")
DIGEST = "630bfd06dce64e4c11d9fa6c2befba8c6af5398131e15053ec835f4dbc313d96"


def parse(answer, lines):
    try:
        return {"issue": "", "choices": plan.mark(answer, lines)}
    except (TypeError, ValueError) as exc:
        return {
            "issue": "reference"
            if str(exc) == "line outside visible excerpt"
            else "form",
            "choices": None,
        }


def collect(root, *, run=False):
    manifest, prompts, visible = plan.collect(root, True)
    need(manifest == plan.verified())
    folder = (root / plan.FOLDER).resolve()
    if run:
        need(
            subprocess.check_output(
                ["codex", "--version"], text=True, timeout=15
            ).strip()
            == engine.VERSION
        )
        folder.mkdir()
    engine.engine.lock(folder / "freeze.json", manifest, run)

    def one(j):
        key, phase, model, _ = manifest["jobs"][j]
        code = key + phase
        text = prompts[code]
        lines = visible[code]
        d = folder / j
        worker = plan.MODELS[model]
        if run:
            data = {
                "input": {"model": worker, "effort": "high", "prompt": text},
                "schema": plan.SHAPE,
            }
            engine.engine.cli._run(d, data, h.arguments(d, worker, False))
        entry = engine.engine.audit.session(
            d, worker, plan.SHAPE, text, lambda ans: parse(ans, lines)
        )
        marks = entry["marks"]
        issue = entry["issue"] or marks["issue"]
        selected = None if issue else marks["choices"]
        if run and issue and engine.exhausted(d):
            raise RuntimeError("quota stop")
        return {
            "receipt": entry["sha"],
            "seconds": entry["time"],
            "issue": issue,
            "usage": entry["usage"],
            "choices": selected,
            "origins": {}
            if not selected
            else {s: lines[v[2]] for s, v in selected.items()},
        }

    jobs = list(manifest["jobs"])
    entries = {}
    if run:
        with ThreadPoolExecutor(max_workers=2) as pool:
            for a, b in zip(jobs[::2], jobs[1::2], strict=True):
                begin = time.monotonic()
                left = pool.submit(one, a)
                time.sleep(2.6)
                right = pool.submit(one, b)
                entries[a] = left.result()
                entries[b] = right.result()
                size = sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())
                if size >= 128 * 1024**2:
                    raise RuntimeError("archive limit")
                print(b, entries[a]["issue"], entries[b]["issue"], size, flush=True)
                time.sleep(max(0, begin + 5.2 - time.monotonic()))
    else:
        entries = {j: one(j) for j in jobs}
    engine.engine.lock(folder / "summary.json", entries, run)
    return {"plan": plan.DIGEST, "entries": entries}


def choices(data):
    manifest = plan.verified()
    need(
        data["plan"] == plan.DIGEST
        and data["entries"].keys() == manifest["jobs"].keys()
    )
    result = {}
    for j, (key, phase, model, rep) in manifest["jobs"].items():
        item = data["entries"][j]
        decision = item["choices"]
        need(bool(item["issue"]) == (decision is None))
        need(set(item["origins"]) == set(decision or {}))
        slot = result.setdefault(key, {}).setdefault(phase, {}).setdefault(model, [])
        need(int(rep) == len(slot) + 1)
        slot.append(decision)
    return result


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    choices(data)
    return data
