"""Independent optional RE3 check. Read the published case index directly.

Join logs by their original path before checking any labels. Only aggregate
results and hashes of count tables are returned. No template learner needed.
"""

import io
import json
import re
from collections import Counter
from random import Random

from scripts import rpc_logs as data

h, need = data.h, data.need
DOC = data.DOC.with_name("STARTUP_WINDOW_CHECK.json")
DIGEST = "ba64362babc7a8356742357b450b7cbc1a429be203175537c54b3a29f1c5ba7b"


def hits(raw):
    try:
        obj = json.loads(raw) if raw.lstrip().startswith("{") else None
    except ValueError:
        obj = None
    if isinstance(obj, dict):
        fields = [
            v
            for v in (obj.get("message"), obj.get("msg"))
            if isinstance(v, str) and v.strip()
        ]
        if fields:
            raw = fields[0]
    body = " ".join(raw.lower().split())
    if re.search(
        r"\b(listening on|server started|service started|application started|starting to listen)\b",
        body,
    ):
        return 1
    if re.search(r"\bstarting (the )?([\w-]+ )?(server|service)\b", body):
        return 1
    if re.search(r"\b(profiling|profiler|tracing) (disabled|enabled)\b", body):
        return 2
    return 0


def recount(values, names, start):
    by_service = {name: [[0, 0, 0] for _ in range(4)] for name in names}
    for second, source, text in values:
        dt = second - start
        if dt < -300 or dt >= 300 or not text or not text.strip():
            continue
        service = (source or "").lower()
        if service not in by_service:
            continue
        j = 0 if dt < -150 else 1 if dt < 0 else 2 if dt < 150 else 3
        cell = by_service[service][j]
        cell[0] += 1
        mark = hits(text)
        if mark:
            cell[mark] += 1
    return by_service


def pick(counts):
    active = {k for k, z in counts.items() if z[2][1]}
    if len(active) == 1:
        service = next(iter(active))
        history = counts[service][1]
        if history[0] > 0 and history[1] == 0:
            return service
    return None


def collect(progress=None):
    import pyarrow.parquet as pq

    src = data.Reader()
    names = data.candidates()
    index = pq.read_table(
        io.BytesIO(src.parquet("cases.parquet")),
        columns=["case", "dataset", "inject_time", "root_cause_service"],
    )
    cases = {
        item["case"]: item for item in index.to_pylist() if item["dataset"] == "RE3-OB"
    }
    need(len(cases) == 30)
    independent = {}
    for i, (name, meta) in enumerate(sorted(cases.items()), 1):
        cols = ["timestamp", "container_name", "message"]
        table = pq.read_table(
            io.BytesIO(src.parquet(name + "/logs.parquet")), columns=cols
        )
        values = zip(*(table[col].to_pylist() for col in cols), strict=True)
        matrix = recount(values, names, meta["inject_time"])
        selection = pick(matrix)
        independent[name] = [matrix, selection, meta["root_cause_service"]]
        if progress:
            progress(i)
    from scripts import startup_window_result as primary

    frozen = primary.t.verified()
    targets = primary.verified()["labels"]
    order = sorted(independent)
    Random(data.s.SEED).shuffle(order)
    out = {}
    for i, item in enumerate(order, 1):
        key = f"u{i:03d}"
        matrix, decision, target = independent[item]
        need(
            (matrix, decision, target)
            == (frozen[key]["windows"], frozen[key]["choices"]["main"], targets[key])
        )
        out[key] = h.digest([matrix, decision, target])
    counts = Counter(
        "absent" if s is None else "correct" if s == y else "wrong"
        for _, s, y in independent.values()
    )
    return {"counts": dict(sorted(counts.items())), "proof": out}


def verified():
    from scripts import startup_window_result as primary

    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST)
    data = primary.t.verified()
    labels = primary.verified()["labels"]
    keys = sorted(k for k in data if k.startswith("u"))
    need(keys == sorted(obj["proof"]))
    for k in keys:
        need(
            obj["proof"][k]
            == h.digest([data[k]["windows"], data[k]["choices"]["main"], labels[k]])
        )
    return obj


if __name__ == "__main__":
    packet = collect()
    need(verified() == packet)
    print(h.encode(packet["counts"]))
