"""R334. Rebuild per-operation pair counts and duration summaries from pinned traces.

Run python -m scripts.path_pairs DIR where DIR contains the R329 manifest.json
and files/{cases.parquet,re2ob_*/traces.parquet}. Only the rebuild needs DuckDB.
"""

import hashlib
import re
from collections import Counter
from pathlib import Path
from random import Random

from scripts import path_summary as b
from scripts import queue_extract as source

h, need = b.h, b.need
MODES = ("normalized", "literal")
DOC = b.source.DOC / "PATH_PAIRS.json"
DIGEST = "2976983a26839818b347707d88952e69217def3239af388eb327e0945ee4ad80"


def prepare(db, split):
    """Input view raw has one record per span. Do not infer kind from duration."""
    start = int(split) * 1000000
    width = source.WINDOW * 1000000
    db.execute(
        """create or replace temp table spans as
        with ids as (
          select traceID t, spanID s, parentSpanID p, serviceName svc,
                 operationName rawop, duration us, startTime ts,
                 count(*) over (partition by traceID, spanID) multiplicity
          from raw
        )
        select t, s, p, if(svc='frontendservice','frontend',svc) svc, rawop, us,
          cast(ts >= ? as int) w,
          coalesce(multiplicity=1 and length(t)>0 and length(s)>0 and us>=0, false) as ok_span
        from ids where ts>=? and ts<?""",
        [start, start - width, start + width],
    )
    names = db.execute("select distinct rawop from spans").fetchall()
    db.execute("create or replace temp table names(rawop varchar, op varchar)")
    keys = [(raw, b.operation(raw)) for (raw,) in names if b.operation(raw)]
    if keys:
        db.executemany("insert into names values (?,?)", sorted(keys))
    db.execute("""create or replace temp table rpc as
        select * from spans join names using (rawop)""")
    db.execute("""create or replace temp table candidates as
        select x.t, x.s, x.w, x.svc a, y.svc b, x.us left_us, y.us right_us,
               x.op, x.rawop pname, y.rawop cname
        from rpc x join rpc y on y.t=x.t and y.p=x.s
        where x.ok_span and y.ok_span and x.w=y.w and x.op=y.op and x.svc<>y.svc""")
    return [
        [w, n, invalid, unparsed]
        for w, n, invalid, unparsed in db.execute("""
            select w, count(*), countif(not ok_span), countif(op is null)
            from spans left join names using (rawop) group by w order by w
        """).fetchall()
    ]


def aggregate(db, literal):
    key = "rawop" if literal else "op"
    names = db.execute(
        f"select w,svc,{key},count(*) from rpc group by all order by 1,2,3"
    ).fetchall()
    db.execute(
        """create or replace temp table edges as
        select w,a,b,if(?,pname,op) as rpc_name,left_us,right_us,
               count(*) over (partition by t,s) as children
        from candidates where not ? or pname=cname""",
        [literal, literal],
    )
    rejected = db.execute("""select w,count(*),countif(children<>1)
        from edges group by w order by w""").fetchall()
    stats = db.execute("""select w,a,b,rpc_name,count(*),median(left_us),
        median(right_us),median(left_us-right_us),countif(left_us<right_us)
        from edges where children=1 group by all order by 1,2,3,4""").fetchall()
    return {
        "groups": [list(r) for r in names],
        "candidates": [list(r) for r in rejected],
        "pairs": [list(r) for r in stats],
    }


def checked(folder, manifest, name):
    file = folder / name
    size, sha = manifest[name]
    need(
        file.stat().st_size == size
        and hashlib.sha256(file.read_bytes()).hexdigest() == sha
    )
    return str(file)


def index(db, folder, manifest):
    need(h.digest(dict(sorted(manifest.items()))) == source.MANIFEST)
    cases = checked(folder, manifest, "cases.parquet")
    rows = db.execute(
        """select "case",inject_time,n_traces from read_parquet(?)
                  where dataset='RE2-OB' order by "case" """,
        [cases],
    ).fetchall()
    need(len(rows) == source.N and len({t[0] for t in rows}) == source.N)
    Random(source.SEED).shuffle(rows)
    return {
        f"q{i:03d}": (checked(folder, manifest, k + "/traces.parquet"), split, n)
        for i, (k, split, n) in enumerate(rows, 1)
    }


def collect(folder):
    import duckdb

    manifest = h.get(folder / "manifest.json")
    pages = b.source.inputs()
    entries = {}
    with duckdb.connect(
        config={"threads": 2, "memory_limit": "1300MB", "max_temp_directory_size": "0B"}
    ) as db:
        mapping = index(db, folder / "files", manifest)
        for k, (file, split, n) in mapping.items():
            db.read_parquet(file).create_view("raw", replace=True)
            need(db.execute("select count(*) from raw").fetchone()[0] == n)
            windows = prepare(db, split)
            need([r[1] for r in windows] == pages[k]["spans"])
            entries[k] = {
                "windows": windows,
                **{mode: aggregate(db, mode == "literal") for mode in MODES},
            }
            if int(k[1:]) % 10 == 0:
                print(k, "paired", flush=True)
    return {"source": source.MANIFEST, "pages": b.source.INPUT, "observations": entries}


def validate(entry, page):
    windows = entry["windows"]
    need([w[0] for w in windows] == [0, 1] and [w[1] for w in windows] == page["spans"])
    for mode in MODES:
        raw = entry[mode]
        totals = Counter()
        available = {}
        for w, service, op, n in raw["groups"]:
            need(
                w in (0, 1)
                and type(n) is int
                and n > 0
                and re.fullmatch("[a-zA-Z0-9_-]+", service)
            )
            need(
                (w, service, op) not in available
                and isinstance(op, str)
                and b.operation(op, True) == op
            )
            available[w, service, op] = n
            totals[w] += n
        for w, n, invalid, unparsed in windows:
            need(0 <= invalid <= n and 0 <= unparsed <= n and totals[w] == n - unparsed)
        edges = Counter()
        seen = set()
        for w, a, c, op, n, pa, child, gap, neg in raw["pairs"]:
            need(
                w in (0, 1)
                and a != c
                and 0 <= neg <= n
                and n > 0
                and min(pa, child) >= 0
            )
            need((w, a, c, op) not in seen)
            seen.add((w, a, c, op))
            need(n <= min(available[w, a, op], available[w, c, op]))
            edges[w] += n
        expected = {}
        for w, n, ambiguous in raw["candidates"]:
            need(w not in expected and w in (0, 1) and 0 <= ambiguous <= n)
            expected[w] = n - ambiguous
        need(all(edges[w] == expected.get(w, 0) for w in (0, 1)))


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST)
    need(obj["source"] == source.MANIFEST and obj["pages"] == b.source.INPUT)
    entries = obj["observations"]
    pages = b.source.inputs()
    need(entries.keys() == pages.keys())
    for k, row in entries.items():
        validate(row, pages[k])
    return entries


if __name__ == "__main__":
    import sys

    data = collect(Path(sys.argv[1]))
    print(h.digest(data))
    need(h.encode(data) == h.encode(h.get(DOC)))
    verified()
