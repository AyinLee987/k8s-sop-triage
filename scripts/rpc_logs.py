"""R337. Count error-word log lines on the pinned RE3-OB sample. Never export text."""

import json
import re
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts import method_sample as s
from scripts import queue_sessions

h, need = s.h, s.need
DOC = s.DOC.with_name("RPC_LOGS.json")
DIGEST = "ef29463f972521809ec4dd079042cae98db69f041d80da0fe8f0056c3b8a8cae"
MANIFEST = "259ca115c822b8638549b1bbc06b37fd327e5c75960aa27c992a77e1730eec0f"
PATTERN = (
    "error|exception|failed|failure|panic|fatal|traceback|timeout|timed out|"
    "unavailable|refused|invalid|denied|aborted|not found"
)


def inventory(obj):
    need(obj["sha"] == s.REV)
    files = {}
    for row in obj["siblings"]:
        name = row["rfilename"]
        if name == "cases.parquet" or re.fullmatch(
            r"re3ob_[a-zA-Z0-9_-]+_[0-9]+/logs[.]parquet", name
        ):
            need(name not in files and 0 < row["size"] == row["lfs"]["size"])
            files[name] = [row["size"], row["lfs"]["sha256"]]
    need(len(files) == s.N + 1 and sum(a for a, _ in files.values()) == 3766035)
    need(h.digest(dict(sorted(files.items()))) == MANIFEST)
    return files


class Reader(s.Reader):
    def __init__(self):
        self.deadline = time.monotonic() + 1800
        self.remaining = 750 * 2**20
        self.files = inventory(
            json.loads(
                self.get(
                    f"api/datasets/phamquiluan/RCAEval/revision/{s.REV}?blobs=true",
                    8 * 2**20,
                )
            )
        )


def candidates():
    return next(iter(queue_sessions.inputs().values()))["services"]


def extract(db, split, n, services):
    """Read raw logs with Unix seconds, using the upstream service equality test."""
    names = {k.lower(): k for k in services}
    need(len(names) == len(services) and 10**9 <= split < 10**10)
    # Check every row before the window filter so a unit mismatch cannot look empty.
    total, bad = db.execute(
        """select count(*), countif("timestamp" is null or
           "timestamp" < 1000000000 or "timestamp" >= 10000000000) from raw"""
    ).fetchone()
    need(total == n and bad == 0)
    groups = db.execute(
        """select case when lower(container_name) in ? then lower(container_name) end as svc,
                  "timestamp" >= ? as side, count(*),
                  countif(regexp_matches(coalesce(message, ''), ?, 'i'))
             from raw where "timestamp" >= ? and "timestamp" < ?
            group by 1, 2 order by 1, 2""",
        [list(names), split, PATTERN, split - 600, split + 600],
    ).fetchall()
    counts = {}
    unmapped = [[0, 0], [0, 0]]
    outside = total
    for key, side, rows, hits in groups:
        pair = (
            unmapped if key is None else counts.setdefault(names[key], [[0, 0], [0, 0]])
        )
        pair[int(side)] = [rows, hits]
        outside -= rows
    return {
        "services": dict(sorted(counts.items())),
        "unmapped": unmapped,
        "n": total,
        "outside": outside,
    }


def build(reader=None):
    import duckdb

    need(duckdb.__version__ == "1.4.3")
    services = candidates()
    if reader is None:
        reader = Reader()
    observations = {}
    with TemporaryDirectory(prefix="rpc-logs-") as folder:
        idx = Path(folder) / "index.parquet"
        idx.write_bytes(reader.parquet("cases.parquet"))
        with duckdb.connect() as db:
            mapping = s.order(db, idx)
            totals = dict(
                db.execute(
                    """select "case", n_logs from read_parquet(?) where dataset='RE3-OB'""",
                    [str(idx)],
                ).fetchall()
            )
        idx.unlink()
        path = Path(folder) / "logs.parquet"
        for qid, (name, split, _) in mapping.items():
            path.write_bytes(reader.parquet(name + "/logs.parquet"))
            with duckdb.connect(
                config={"threads": 2, "max_temp_directory_size": "0B"}
            ) as db:
                db.read_parquet(str(path)).create_view("raw")
                observations[qid] = extract(db, split, totals[name], services)
            path.unlink()
            if len(observations) % 5 == 0:
                print(qid, "counted", flush=True)
            time.sleep(0.4)
    data = {"source": MANIFEST, "observations": observations}
    validated(data)
    return data


def validated(data):
    need(set(data) == {"source", "observations"} and data["source"] == MANIFEST)
    obs = data["observations"]
    need(list(obs) == [f"u{i:03d}" for i in range(1, s.N + 1)])
    allowed = set(candidates())
    for item in obs.values():
        need(set(item) == {"services", "unmapped", "n", "outside"})
        named = item["services"]
        need(named.keys() <= allowed)
        n, outside = item["n"], item["outside"]
        need(type(n) is int and type(outside) is int and 0 <= outside <= n)
        total = outside
        for pair in [item["unmapped"], *named.values()]:
            need(len(pair) == 2)
            for count, hits in pair:
                need(type(count) is int and type(hits) is int and 0 <= hits <= count)
                total += count
        need(total == n and all(a[0] + b[0] > 0 for a, b in named.values()))
    return obs


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    return validated(data)
