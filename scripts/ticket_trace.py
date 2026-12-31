"""R405. Same-window trace enrichment for valid ticket first registrations."""

from io import BytesIO

from scripts import handoff_windows as windows
from scripts import ticket_first_result as first

t, h, need = first.t, first.h, first.need
tt = t.prefix.tt
DOC = t.DOC.with_name("TICKET_TRACE.json")
DIGEST = "9dfcc6e069522d85e7bc89b66c0d82bba1f60a3134d99fd60a972d22a32a53f0"
US = 10**6


def reasons(rows, counts):
    problems = []
    if min(counts) < 30:
        problems.append("spans")
    if not any(a and b and min(a[0], b[0]) >= 10 for _, _, a, b, _ in rows):
        problems.append("support")
    return problems


def emitter(rows, names):
    if not rows:
        return None
    leaders = {r[0] for r in rows if r[-1] == rows[0][-1]}
    if len(leaders) != 1 or (len(rows) == 20 and rows[0][-1] == rows[-1][-1]):
        return None
    name = leaders.pop()
    return name if name in names else None


def extract(frame, cut, names):
    import numpy as np
    import pandas as pd

    start = frame.startTime
    duration = frame.duration
    ok = (
        np.isfinite(start)
        & np.isfinite(duration)
        & (start >= 0)
        & (duration >= 0)
        & frame.operationName.str.strip().str.len().gt(0)
        & frame.serviceName.str.strip().str.len().gt(0)
    )
    end = start + duration - cut * US
    mask = ok & (end >= -600 * US) & (end < t.prefix.WINDOW * US)
    q = frame.loc[mask, ["serviceName", "operationName"]].copy()
    q["after"] = end[mask] >= 0
    q["ms"] = duration[mask] / 1000
    status = pd.to_numeric(frame.loc[mask, "statusCode"], errors="coerce")
    q["known"] = status.notna()
    q["error"] = q.known & (status != 0) & ~status.between(200, 399)
    mapping = {v: tt.safe_name(v, i) for i, v in enumerate(q.operationName.unique())}
    need(len(set(mapping.values())) == len(mapping))
    need(all(tt.SERVICE.fullmatch(v) for v in q.serviceName.unique()))
    rows = []
    for (src, op), g in q.groupby(["serviceName", "operationName"], sort=False):
        left, right = windows.part(g[~g.after]), windows.part(g[g.after])
        rows.append([src, mapping[op], left, right, windows.delta(left, right)])
    rows.sort(key=lambda v: -v[-1])
    rows = rows[:20]
    n = int(q.after.sum())
    counts = [len(q) - n, n]
    problems = reasons(rows, counts)
    record = {
        "trace": rows,
        "spans": counts,
        "discarded": int((~ok).sum()),
        "status": int(q.known.sum()),
        "masked": sum(row[1].startswith("op_") for row in rows),
        "emitter": emitter(rows, names),
        "eligible": not problems,
        "reasons": problems,
    }
    h.safe(h.encode(record))
    return record


def ready(items, first_score, labels):
    keys = sorted(k for k, p in items.items() if p["eligible"])
    wrong = sorted(set(keys) & set(first_score["all"]["selectable_wrong"]))
    return {
        "eligible": keys,
        "wrong": wrong,
        "advance": len(wrong) >= 5 and len({labels[k]["service"] for k in wrong}) >= 2,
    }


def collect(progress=None, snapshot=None):
    import pandas as pd
    import pyarrow as pa

    from scripts import ticket_trace_check

    result = first.verified()
    need(result["score"]["advance"])
    decisions, _ = first.run.verified()
    data = t.prefix.verified()
    need((pd.__version__, pa.__version__) == ("2.3.3", "24.0.0"))
    reader = tt.Reader()
    reader.remaining = t.prefix.TRACE - (tt.CAP - reader.remaining)
    keys, meta = t.prefix.load_index(reader, ["n_traces", "inject_time"])
    need(h.digest(keys) == data["order"])
    pages = {}
    for k, name in keys.items():
        if not decisions.get(k):
            continue
        df = pd.read_parquet(
            BytesIO(reader.parquet(name + "/traces.parquet")), columns=tt.COLUMNS
        )
        need(len(df) == meta.at[name, "n_traces"])
        cut = int(meta.at[name, "inject_time"])
        record = extract(df, cut, data["services"])
        ticket_trace_check.check(df, cut, record)
        pages[k] = record
        del df
        if snapshot:
            snapshot(k, record, reader.remaining)
        if progress:
            progress(k)
    return {"source": [t.prefix.DIGEST, first.run.DIGEST], "items": pages}


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and d["source"] == [t.prefix.DIGEST, first.run.DIGEST])
    records = d["items"]
    answers, _ = first.run.verified()
    need(set(records) == {k for k, v in answers.items() if v})
    names = t.prefix.verified()["services"]
    for v in records.values():
        rows = v["trace"]
        need(len(rows) <= 20 and v["reasons"] == reasons(rows, v["spans"]))
        need(
            v["eligible"] == (not v["reasons"]) and v["emitter"] == emitter(rows, names)
        )
        need(v["masked"] == sum(x[1].startswith("op_") for x in rows))
        need(0 <= v["status"] <= sum(v["spans"]))
        need([x[4] for x in rows] == sorted((x[4] for x in rows), reverse=True))
        for src, op, lhs, rhs, value in rows:
            need(
                tt.SERVICE.fullmatch(src)
                and (
                    tt.safe_name(op, 0) == op
                    or (op.startswith("op_") and op[3:].isdigit())
                )
            )
            need(value == windows.delta(lhs, rhs))
            for p in (lhs, rhs):
                if p:
                    need(p[0] > 0 and 0 <= p[4] <= p[3] <= p[0] and 0 <= p[1] <= p[2])
    return records


def eligibility():
    result = first.verified()
    return ready(verified(), result["score"], result["labels"])


if __name__ == "__main__":
    print(eligibility())
    need(h.digest(collect(print)) == DIGEST)
