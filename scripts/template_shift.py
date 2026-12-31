"""R388. Learn log templates only from the earliest interval for each service.

Public output contains aggregate counts and distances. Neither messages nor
learned templates are persisted. Rebuilding requires pyarrow and drain3==0.9.11.
"""

import argparse
import io
import json
import re
from collections import Counter
from fractions import Fraction
from importlib.metadata import version
from random import Random

from scripts import rpc_logs as logs

h, need = logs.h, logs.need
DOC = logs.DOC.with_name("TEMPLATE_SHIFT.json")
DIGEST = "4fd61f18edfe1420ebcb91ba0990509ea0c3bf43a853e5c21cc2726b93fca4b7"
METHODS = ("drain", "all", "literal", "word", "unknown", "count")
HIT = re.compile(logs.PATTERN, re.IGNORECASE)
UUID = re.compile(r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b", re.IGNORECASE)
LONG = re.compile(r"\b[0-9a-f]{12,}\b", re.IGNORECASE)
NUM = re.compile(r"\d+")
LIMIT = Fraction(1, 5)


def normalize(value):
    value = value.strip()
    if value.startswith("{"):
        try:
            obj = json.loads(value)
        except ValueError:
            obj = None
        if isinstance(obj, dict):
            for key in ("message", "msg"):
                v = obj.get(key)
                if isinstance(v, str) and v.strip():
                    value = v
                    break
    text = " ".join(value.split())
    return NUM.sub("<num>", LONG.sub("<hex>", UUID.sub("<uuid>", text)))


def slices(data, split, names, ref):
    """Partition by original timestamp and retain source order for ties."""
    need(data.num_rows == ref["n"])
    buckets = {name: [[] for _ in range(8)] for name in names}
    measured = {name: [[0, 0], [0, 0]] for name in names}
    other = [[0, 0], [0, 0]]
    outside = 0
    for stamp, container, body in zip(
        *(c.to_pylist() for c in data.columns), strict=True
    ):
        need(stamp is not None and 10**9 <= stamp < 10**10)
        side = int(stamp >= split)
        idx = int((stamp - split + 600) // 150)
        if not 0 <= idx < 8:
            outside += 1
            continue
        key = (container or "").lower()
        counts = measured.get(key, other)[side]
        counts[0] += 1
        msg = body or ""
        hit = bool(HIT.search(msg))
        counts[1] += hit
        if key in buckets and msg.strip():
            buckets[key][idx].append((stamp, normalize(msg), hit))
    observed = {k: v for k, v in measured.items() if sum(w[0] for w in v)}
    need(
        observed == ref["services"]
        and other == ref["unmapped"]
        and outside == ref["outside"]
    )
    for windows in buckets.values():
        for values in windows:
            values.sort(key=lambda x: x[0])
    return buckets


def ten(values):
    n = len(values)
    need(n >= 10)
    return [values[(2 * i + 1) * n // 20] for i in range(10)]


def variation(x, y):
    if isinstance(x, int):
        return Fraction(abs(x - y), max(x, y))
    a, b = x.total(), y.total()
    return Fraction(
        sum(abs(x[k] * b - y[k] * a) for k in x.keys() | y.keys()), 2 * a * b
    )


def distance(windows):
    # One-indexed inputs 2..8 (interval 1 is reserved for training).
    x, y, base, *post = windows
    need(len(post) == 4)
    contrasts = [
        variation(x, y),
        variation(y, base),
        *(variation(base, z) for z in post),
    ]
    return [list(v.as_integer_ratio()) for v in contrasts]


def analyze(windows):
    counts = [len(w) for w in windows]
    out = {"counts": counts}
    need(len(counts) == 8)
    if min(counts) < 10:
        return out
    from drain3.drain import Drain

    miner = Drain(depth=4, sim_th=0.4)
    for _, message, _ in windows[0]:
        miner.add_log_message(message)
    lookup = {}

    def match(message):
        if message not in lookup:
            c = miner.match(message, full_search_strategy="always")
            lookup[message] = 0 if c is None else c.cluster_id
        return lookup[message]

    chosen = [ten(w) for w in windows[1:]]
    full = [Counter(match(msg) for _, msg, _ in w) for w in windows[1:]]
    drain = [Counter(match(msg) for _, msg, _ in w) for w in chosen]
    distributions = {
        "drain": drain,
        "all": full,
        "literal": [Counter(msg for _, msg, _ in w) for w in chosen],
        "word": [Counter(hit for _, _, hit in w) for w in chosen],
        "unknown": [Counter(match(msg) == 0 for _, msg, _ in w) for w in chosen],
        "count": counts[1:],
    }
    out.update(
        clusters=len(miner.clusters),
        unknown=[w[0] for w in full],
        sample_unknown=[w[0] for w in drain],
        vanished=sum(
            v
            for key, v in full[2].items()
            if key and all(not row[key] for row in full[3:])
        ),
        diff={k: distance(v) for k, v in distributions.items()},
    )
    return out


def grade(row, policy):
    base, early, *later = [
        Fraction(*v) for v in row["diff"].get(policy, row["diff"]["drain"])
    ]
    if policy == "pre":
        return early - base
    if policy == "onset":
        return later[0] - base
    return sorted(later)[1] - base


def choose(rows, policy):
    need(policy in (*METHODS, "pre", "onset"))
    scores = {k: grade(row, policy) for k, row in rows.items() if "diff" in row}
    highest = max(scores.values(), default=Fraction())
    heads = [k for k, v in scores.items() if v == highest]
    return heads[0] if highest >= LIMIT and len(heads) == 1 else None


def picks(tables):
    return {
        k: {name: choose(v, name) for name in (*METHODS, "pre", "onset")}
        for k, v in tables.items()
    }


def collect(progress=None):
    import pyarrow.parquet as pq

    need(version("drain3") == "0.9.11")
    reader = logs.Reader()

    def read(name, columns):
        return pq.read_table(io.BytesIO(reader.parquet(name)), columns=columns)

    index = read(
        "cases.parquet", ["case", "dataset", "inject_time", "n_logs"]
    ).to_pylist()
    ordered = sorted(
        (x for x in index if x["dataset"] == "RE3-OB"), key=lambda x: x["case"]
    )
    Random(logs.s.SEED).shuffle(ordered)
    refs = logs.verified()
    need(len(ordered) == len(refs) == 30)
    names = logs.candidates()
    tables = {}
    for i, item in enumerate(ordered, 1):
        key = f"u{i:03d}"
        data = read(
            item["case"] + "/logs.parquet", ["timestamp", "container_name", "message"]
        )
        need(data.num_rows == item["n_logs"])
        buckets = slices(data, item["inject_time"], names, refs[key])
        tables[key] = {name: analyze(v) for name, v in buckets.items()}
        if progress:
            progress(key)
    return {"source": logs.DIGEST, "tables": tables, "picks": picks(tables)}


def verified():
    result = h.get(DOC)
    need(h.digest(result) == DIGEST and result["source"] == logs.DIGEST)
    refs = logs.verified()
    names = set(logs.candidates())
    need(refs.keys() == result["tables"].keys())
    for k, services in result["tables"].items():
        need(names == services.keys())
        for name, row in services.items():
            counts = row["counts"]
            prev = refs[k]["services"].get(name, [[0, 0], [0, 0]])
            need(len(counts) == 8 and ("diff" in row) == (min(counts) >= 10))
            need(sum(counts[:4]) <= prev[0][0] and sum(counts[4:]) <= prev[1][0])
            if "diff" in row:
                need(
                    set(row["diff"]) == set(METHODS)
                    and 0 <= row["vanished"] <= counts[3]
                )
                for dist in row["diff"].values():
                    need(len(dist) == 6 and all(0 <= a <= b and b > 0 for a, b in dist))
                need(
                    all(
                        0 <= u <= n
                        for u, n in zip(row["unknown"], counts[1:], strict=True)
                    )
                )
    need(result["picks"] == picks(result["tables"]))
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--rebuild", action="store_true")
    obj = verified()
    if cli.parse_args().rebuild:
        need(obj == collect())
    for k, v in obj["picks"].items():
        print(k, h.encode(v))
