"""R335. Extract RE3-OB pairs without exposing diagnosis labels to the policy.

Only the optional rebuild (--rebuild) fetches public data and requires DuckDB.
Each trace file is checked against a pinned inventory before being opened.
"""

import argparse
import hashlib
import json
import re
import time
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from scripts import path_pairs as p

h, need = p.h, p.need
REV = p.source.REV
MANIFEST = "5f1a2e0ef05d173fdaa62e4208ed786eb1680b461088b3166b3b7a0e4e300aec"
N = 30
SEED = 202612335
PREFIX = "https://huggingface.co/"
DOC = p.b.source.DOC / "METHOD_SAMPLE.json"
DIGEST = "a22e431fa87174236a88c671558750bb771977388a471f87965a8bd29b166ab2"


def inventory(obj):
    need(obj["sha"] == REV)
    files = {}
    for row in obj["siblings"]:
        name = row["rfilename"]
        if name == "cases.parquet" or re.fullmatch(
            r"re3ob_[a-zA-Z0-9_-]+_[0-9]+/traces[.]parquet", name
        ):
            need(0 < row["size"] == row["lfs"]["size"] <= 48 * 2**20)
            need(name not in files)
            files[name] = [row["size"], row["lfs"]["sha256"]]
    need(len(files) == N + 1 and h.digest(dict(sorted(files.items()))) == MANIFEST)
    return files


class Reader:
    def __init__(self):
        self.deadline = time.monotonic() + 1800
        self.remaining = 750 * 2**20
        self.files = inventory(
            json.loads(
                self.get(
                    f"api/datasets/phamquiluan/RCAEval/revision/{REV}?blobs=true",
                    8 * 2**20,
                )
            )
        )

    def get(self, suffix, limit):
        for attempt in range(3):
            need(time.monotonic() + 75 < self.deadline and self.remaining >= limit)
            request = Request(
                PREFIX + suffix,
                headers={
                    "User-Agent": "RCA-evaluation/1.0 (public telemetry research)"
                },
            )
            self.remaining -= limit
            try:
                with urlopen(request, timeout=60) as response:
                    need(response.status == 200)
                    data = response.read(limit + 1)
                    need(len(data) <= limit)
                    return data
            except OSError as exc:
                if attempt == 2:
                    raise
                wait = 4 * (2**attempt)
                if isinstance(exc, HTTPError):
                    if exc.code == 429:
                        wait = max(wait, int(exc.headers.get("Retry-After", "60")))
                    elif exc.code < 500:
                        raise
                need(time.monotonic() + wait < self.deadline)
                time.sleep(wait)
        raise RuntimeError("download did not finish")

    def parquet(self, name):
        size, sha = self.files[name]
        data = self.get(f"datasets/phamquiluan/RCAEval/resolve/{REV}/{name}", size)
        need(len(data) == size and hashlib.sha256(data).hexdigest() == sha)
        return data


def order(db, file):
    items = db.execute(
        """select "case", inject_time,n_traces from read_parquet(?)
                        where dataset='RE3-OB' order by "case" """,
        [str(file)],
    ).fetchall()
    need(len(items) == N and len({r[0] for r in items}) == N)
    Random(SEED).shuffle(items)
    return {f"u{i:03d}": r for i, r in enumerate(items, 1)}


def labels(db, file):
    """Only for subsequent scoring, after locking predictions."""
    mapping = order(db, file)
    reference = {
        k: {"service": srv, "fault": fault}
        for k, srv, fault in db.execute(
            """select "case",root_cause_service,fault from read_parquet(?)
           where dataset='RE3-OB'""",
            [str(file)],
        ).fetchall()
    }
    return {q: reference[name] for q, (name, _, _) in mapping.items()}


def extract(db, split, n):
    need(db.execute("select count(*) from raw").fetchone()[0] == n)
    fields = {r[0] for r in db.execute("describe raw").fetchall()}
    status = "countif(statusCode is null)" if "statusCode" in fields else "count(*)"
    required = {
        "startTime",
        "traceID",
        "spanID",
        "parentSpanID",
        "duration",
        "serviceName",
        "operationName",
    }
    if "startTime" not in fields:
        return {"n": n, "status": None, "missing": ["startTime"], "pairs": None}
    boundary = split * 1000000
    observed = db.execute(
        f"""select cast(startTime>=? as int) w, count(*), {status}
                       from raw where startTime>=? and startTime<? group by w order by w""",
        [boundary, boundary - 600000000, boundary + 600000000],
    ).fetchall()
    counts = {w: [num, empty] for w, num, empty in observed}
    result = {
        "n": n,
        "status": [counts.get(w, [0, 0]) for w in (0, 1)],
        "missing": sorted(required - fields),
        "pairs": None,
    }
    if result["missing"] or len(counts) != 2:
        return result
    entry = {
        "windows": p.prepare(db, split),
        **{mode: p.aggregate(db, mode == "literal") for mode in p.MODES},
    }
    p.validate(entry, {"spans": [counts[w][0] for w in (0, 1)]})
    result["pairs"] = entry
    return result


def rebuild(labels_only=False):
    import duckdb

    reader = Reader()
    with TemporaryDirectory(prefix="method-study-") as folder:
        base = Path(folder)
        idx = base / "index.parquet"
        idx.write_bytes(reader.parquet("cases.parquet"))
        with duckdb.connect() as db:
            if labels_only:
                return labels(db, idx)
            mapping = order(db, idx)
        output = {}
        for q, (name, split, n) in mapping.items():
            file = base / "trace.parquet"
            file.write_bytes(reader.parquet(name + "/traces.parquet"))
            with duckdb.connect(
                config={
                    "threads": 2,
                    "memory_limit": "1200MB",
                    "max_temp_directory_size": "0B",
                }
            ) as db:
                db.read_parquet(str(file)).create_view("raw")
                output[q] = extract(db, split, n)
            file.unlink()
            if int(q[1:]) % 5 == 0:
                print(q, "paired", flush=True)
            time.sleep(0.4)
        return {"source": MANIFEST, "observations": output}


def validated(data):
    need(
        data["source"] == MANIFEST
        and list(data["observations"]) == [f"u{i:03d}" for i in range(1, N + 1)]
    )
    rows = data["observations"]
    for obs in rows.values():
        n, counts, missing = obs["n"], obs["status"], obs["missing"]
        need(type(n) is int and n >= 0)
        if counts is None:
            need("startTime" in missing and obs["pairs"] is None)
            continue
        need(
            len(counts) == 2
            and sum(v for v, _ in counts) <= n
            and all(0 <= null <= v for v, null in counts)
        )
        if missing or not all(q[0] for q in counts):
            need(obs["pairs"] is None)
        else:
            p.validate(obs["pairs"], {"spans": [v for v, _ in counts]})
    return rows


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    return validated(data)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "--rebuild",
        action="store_true",
        help="Read the pinned public dataset and verify published summaries.",
    )
    args = cli.parse_args()
    if args.rebuild:
        need(h.digest(rebuild()) == DIGEST)
    print(len(verified()), "tickets")
