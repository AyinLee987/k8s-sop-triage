"""R336. Rebuild status counts and paired leaf-error summaries for 30 RE3-OB incidents.

The regular checks use published aggregate data. Only --rebuild reads source data.
"""

import argparse
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts import method_sample as s
from scripts import status_children as children

h, need = s.h, s.need
DOC = s.DOC.with_name("STATUS_ARCHIVE.json")
DIGEST = "25b2d24f734cf9ca83c2c7e4c68cd6c1f727be1af541db45bfc6d072f53bf459"
FIELDS = ["startTime", "duration", "statusCode", "operationName", "serviceName"]


def counts(frame, split):
    """Use the real pandas dtype. Never label absence as a successful call."""
    import pandas as pd

    t = frame["startTime"] / 1e6
    use = (t >= split - 600) & (t < split + 600)
    before = frame.loc[use & (t < split)]
    after = frame.loc[use & (t >= split)]
    raw = frame["statusCode"]
    status = pd.to_numeric(raw, errors="coerce")
    rule = (status != 0) & ~status.between(200, 399)
    err = status.notna() & rule
    has_status = bool(status[use].notna().any())
    detail = []
    for part in (before, after):
        m = part.index
        numeric = status.loc[m]
        hist = numeric.value_counts(dropna=True)
        need(all(int(v) == v for v in hist.index))
        detail.append(
            {
                "n": len(m),
                "missing": int(part["statusCode"].isna().sum()),
                "unknown": int(numeric.isna().sum()),
                "codes": [[int(v), int(n)] for v, n in hist.sort_index().items()],
                "legacy": int(rule.loc[m].sum()) if has_status else None,
                "explicit": int(err.loc[m].sum()) if has_status else None,
            }
        )
    # The original callable fixes group order, quantiles and status denominator.
    original, spans = s.p.source.trace_summary(frame, split)
    # Only for computing the numeric error mask of the second ranking.
    # The per-window missing counts and the visible unknowns remain separate.
    second = frame.copy()
    if has_status:
        second["statusCode"] = status.where(status.notna(), 0)
    revised, other = s.p.source.trace_summary(second, split)
    need(spans == other == [len(before), len(after)])
    grouped = frame.loc[use, ["serviceName", "operationName"]].copy()
    grouped["after"] = t[use] >= split
    grouped["unknown"] = status[use].isna()
    grouped["explicit"] = err[use]
    grouped["legacy"] = rule[use]
    audit = grouped.groupby(
        ["serviceName", "operationName", "after"], sort=False, dropna=False
    )[["unknown", "explicit", "legacy"]].sum()

    def selected(table, key):
        out = []
        for row in table:
            a, c = row["service"], row["operation"]
            values = []
            for side, field in enumerate(["before", "after"]):
                entry = row[field]
                if entry is None:
                    values.append(None)
                    continue
                checks = audit.loc[(a, c, bool(side))]
                if has_status:
                    need(entry["errors"] == int(checks[key]))
                values.append(
                    [entry["requests"], entry.get("errors"), int(checks["unknown"])]
                )
            out.append([a, c, *values, row["change"]])
        return out

    return {
        "read_type": str(raw.dtype),
        "type": str(status.dtype),
        "counts": detail,
        "A": selected(original, "legacy"),
        "B": selected(revised, "explicit"),
    }


def crosscheck(entry, ref):
    chart = entry["tools"]
    counts = chart["counts"]
    need([[d["n"], d["missing"]] for d in counts] == ref["status"])
    for side, d in enumerate(counts):
        need(0 <= d["missing"] <= d["unknown"] <= d["n"])
        need(sum(n for _, n in d["codes"]) + d["unknown"] == d["n"])
        if d["explicit"] is not None:
            need(
                sum(n for code, n in d["codes"] if code != 0 and not 200 <= code <= 399)
                == d["explicit"]
            )
            need(0 <= d["legacy"] - d["explicit"] <= d["unknown"])
        included = [r[side] for r in entry["children"]["services"].values()]
        invalid = entry["children"]["invalid"][side]
        need(sum(r["main"][0] for r in included) + invalid == d["n"])
        need(
            0
            <= d["unknown"] - sum(r["main"][0] - r["known"][0] for r in included)
            <= invalid
        )
        need(0 <= (d["explicit"] or 0) - sum(r["main"][1] for r in included) <= invalid)


def rebuild():
    import duckdb
    import numpy as np
    import pandas as pd
    import pyarrow

    versions = [pd.__version__, np.__version__, pyarrow.__version__, duckdb.__version__]
    need(versions == ["2.3.3", "2.3.5", "24.0.0", "1.4.3"])
    ref = s.verified()
    reader = s.Reader()
    answers = {}
    with TemporaryDirectory(prefix="status-sample-") as folder:
        file = Path(folder) / "index.parquet"
        file.write_bytes(reader.parquet("cases.parquet"))
        with duckdb.connect() as db:
            order = s.order(db, file)
        for k, (name, split, n) in order.items():
            trace = Path(folder) / "trace.parquet"
            trace.write_bytes(reader.parquet(name + "/traces.parquet"))
            frame = pd.read_parquet(trace, columns=FIELDS)
            need(len(frame) == n == ref[k]["n"])
            chart = counts(frame, split)
            with duckdb.connect(
                config={
                    "threads": 2,
                    "memory_limit": "1200MB",
                    "max_temp_directory_size": "0B",
                }
            ) as db:
                db.read_parquet(str(trace)).create_view("raw")
                tally = children.count(db, split)
            trace.unlink()
            answers[k] = {"tools": chart, "children": tally}
            crosscheck(answers[k], ref[k])
            if int(k[1:]) % 5 == 0:
                print(k, "verified", flush=True)
            time.sleep(0.4)
    return {"sample": s.DIGEST, "versions": versions, "observations": answers}


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and obj["sample"] == s.DIGEST)
    entries = obj["observations"]
    ref = s.verified()
    need(entries.keys() == ref.keys())
    for k, item in entries.items():
        crosscheck(item, ref[k])
    return entries


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--rebuild", action="store_true")
    args = cli.parse_args()
    if args.rebuild:
        need(h.digest(rebuild()) == DIGEST)
    print(len(verified()), "incidents")
