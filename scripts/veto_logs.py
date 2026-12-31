"""R340. Count log word hits on RE2-OB, using the R329 order and R337 windows."""

import argparse
import json
import re
import time
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory

from scripts import queue_extract as q
from scripts import rpc_logs as logs

s, h, need = logs.s, logs.h, logs.need
DOC = logs.DOC.with_name("VETO_LOGS.json")
MANIFEST = "7bf2d80a1aa1eab50ffbf0698b6a5ff723c16d7683e09f87c8b3e83f66436958"
DIGEST = "1b93129591be039b1b6534032d901f0e309acf1f937b694738c0a69c0c415abe"


def inventory(index):
    """Cross-check old inventories from metadata only. No metrics or traces fetched."""
    old = q.inventory(index)
    prior = logs.inventory(index)
    files = {}
    for item in index["siblings"]:
        name = item["rfilename"]
        if name == "cases.parquet" or re.fullmatch(
            r"re2ob_[a-zA-Z0-9_-]+_[0-9]+/logs[.]parquet", name
        ):
            need(name not in files and 0 < item["size"] == item["lfs"]["size"])
            files[name] = [item["size"], item["lfs"]["sha256"]]
    need(files["cases.parquet"] == old["cases.parquet"] == prior["cases.parquet"])
    need(len(files) == q.N + 1 and sum(a for a, _ in files.values()) == 29017403)
    files = dict(sorted(files.items()))
    need(h.digest(files) == MANIFEST)
    return files


class Reader(s.Reader):
    def __init__(self):
        self.deadline = time.monotonic() + 1800
        self.remaining = 750 * 2**20
        self.files = inventory(
            json.loads(
                self.get(
                    f"api/datasets/phamquiluan/RCAEval/revision/{q.REV}?blobs=true",
                    8 * 2**20,
                )
            )
        )


def order(db, file):
    """Use queue_extract.source_order's sorted case names and seed, without labels."""
    rows = db.execute(
        """select "case", inject_time, n_logs from read_parquet(?) where dataset='RE2-OB'""",
        [str(file)],
    ).fetchall()
    cases = {name: (name, int(split), n) for name, split, n in rows}
    need(len(rows) == len(cases) == q.N)
    names = sorted(cases)
    Random(q.SEED).shuffle(names)
    return {f"q{i:03d}": cases[k] for i, k in enumerate(names, 1)}


def extract(db, split, n, services):
    fields = {k: typ for k, typ, *_ in db.execute("describe raw").fetchall()}
    need(
        fields
        == {"timestamp": "BIGINT", "container_name": "VARCHAR", "message": "VARCHAR"}
    )
    return logs.extract(db, split, n, services)


def build(reader=None):
    import duckdb

    need(duckdb.__version__ == "1.4.3" and s.REV == q.REV and q.WINDOW == 600)
    services = logs.candidates()
    need(len(services) == len(set(services)) == 16)
    if reader is None:
        reader = Reader()
    observations = {}
    with TemporaryDirectory(prefix="veto-logs-") as folder:
        file = Path(folder) / "source.parquet"
        file.write_bytes(reader.parquet("cases.parquet"))
        with duckdb.connect() as db:
            mapping = order(db, file)
        file.unlink()
        need(
            set(reader.files)
            == {"cases.parquet"} | {k + "/logs.parquet" for k, _, _ in mapping.values()}
        )
        for qid, (name, split, n) in mapping.items():
            file.write_bytes(reader.parquet(name + "/logs.parquet"))
            with duckdb.connect(
                config={"threads": 2, "max_temp_directory_size": "0B"}
            ) as db:
                db.read_parquet(str(file)).create_view("raw")
                record = extract(db, split, n, services)
            file.unlink()
            observations[qid] = record
            if any(rows for rows, _ in record["unmapped"]):
                print(qid, "unmapped service", flush=True)
            if len(observations) % 10 == 0:
                print(qid, "checked", flush=True)
            time.sleep(0.4)
    data = {"source": MANIFEST, "observations": observations}
    validated(data)
    return data


def validated(data):
    need(set(data) == {"source", "observations"} and data["source"] == MANIFEST)
    rows = data["observations"]
    need(list(rows) == [f"q{i:03d}" for i in range(1, q.N + 1)])
    allowed = set(logs.candidates())
    for record in rows.values():
        need(set(record) == {"services", "n", "outside", "unmapped"})
        named = record["services"]
        need(named.keys() <= allowed)
        n, outside = record["n"], record["outside"]
        need(type(n) is int and type(outside) is int and 0 <= outside <= n)
        total = outside
        for pair in [record["unmapped"], *named.values()]:
            need(len(pair) == 2)
            for count, hits in pair:
                need(type(count) is int and type(hits) is int and 0 <= hits <= count)
                total += count
        need(
            total == n and all(early[0] + late[0] > 0 for early, late in named.values())
        )
    return rows


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST)
    return validated(obj)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--rebuild", action="store_true")
    if cli.parse_args().rebuild:
        need(h.digest(build()) == DIGEST)
    rows = verified()
    print(len(rows), "tickets", sum(v["n"] for v in rows.values()), "lines")
