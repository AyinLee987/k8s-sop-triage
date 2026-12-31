"""R331. Form candidate lists from the public task and event-time records only."""

import hashlib
import re
from datetime import UTC, datetime, timedelta

from scripts import harness_session as h
from triage.redecision import require

REVISION = "69cf36430b43024d02530c610b1a4738b5c9a7fb"
BASE = "https://www.aiops.cn/gitlab/aiops-live-benchmark/agenticopseval/-/raw/69cf36430b43024d02530c610b1a4738b5c9a7fb/RCA100/"
ORDER = "e7c2b561d49dbb5a5be7f6a542c89ec01c2980cd1ca821e02b315027b96f48bf"


def hashed(data):
    return hashlib.sha256(data).hexdigest()


def sample(index):
    catalogue = index["task_to_case_id"]
    require(set(catalogue) == {f"t{i:03d}" for i in range(1, 104)})
    require(len(set(catalogue.values())) == 103)
    require(all(re.fullmatch(r"F\d+-[^.]+\..+", v) for v in catalogue.values()))
    wanted = sorted(
        k
        for k, v in catalogue.items()
        if v.split(".", 1)[0].split("-", 1)[1] == "redisUnavailable"
    )
    rest = sorted(
        set(catalogue) - set(wanted), key=lambda k: hashed(("202612331/" + k).encode())
    )[:8]
    require(len(wanted) == 4 and len(rest) == 8)
    order = wanted + rest
    require(hashed(" ".join(order).encode()) == ORDER)
    return order


def micros(text):
    value = datetime.fromisoformat(text)
    require(value.tzinfo is not None)
    return (value - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(microseconds=1)


def windows(task):
    x = task["alert_window"]
    a, b = micros(x["start"]), micros(x["end"])
    c = min(b, micros(task["alert_trigger_time"]))
    require(b >= a)
    return {"trigger": [a, c] if c >= a else None, "full": [a, b]}


def names(items):
    return sorted({x for x in items if isinstance(x, str) and x.strip()})


def observe(db, directory, window):
    if window is None:
        return None
    early, late = window
    path = directory / "metrics.parquet"
    traces = directory / "traces.parquet"
    if not (path.is_file() and traces.is_file()):
        return None
    metrics = db.execute(
        """
        select entity_name,service,count(*) from read_parquet(?)
        where isfinite(value) and time between ? and ?
        group by entity_name,service
    """,
        [str(path), early, late],
    ).fetchall()
    entities = names(a for a, _, _ in metrics)
    tags = names(b for _, b, _ in metrics)
    db.execute(
        """
        create or replace temp table visible as
        with source as (
            select traceId as tr,spanId as sp,parentSpanId as parent,serviceName as svc,
                try_cast(startTime as bigint) as ts,try_cast(endTime as bigint) as te,
                try_cast(duration as bigint) as duration_ns
            from read_parquet(?)
        )
        select tr,sp,parent,svc from source
        where te between ? and ? and ts<=te and duration_ns>=0 and length(trim(svc))>0
    """,
        [str(traces), early * 1000, late * 1000],
    )
    count, services = db.execute(
        "select count(*), list(distinct svc) from visible"
    ).fetchone()
    edges = db.execute("""
        select distinct p.svc,c.svc from visible as p join visible as c
        on p.tr=c.tr and p.sp=c.parent
        where p.svc<>c.svc and p.tr<>'' and p.sp<>'' and c.sp<>'' and c.sp<>p.sp
        order by 1,2
    """).fetchall()
    db.execute("drop table visible")
    spans = names(services or [])
    current = set(tags) | set(entities)
    return {
        "metrics": sum(n for _, _, n in metrics),
        "spans": count,
        "entities": entities,
        "tags": tags,
        "traced": spans,
        "edges": [list(z) for z in edges],
        "both": sorted(current.intersection(spans)),
        "trace_only": sorted(set(spans) - current),
    }


def fingerprint(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_case(db, directory):
    files = {
        name: fingerprint(directory / name)
        for name in ("task.json", "metrics.parquet", "traces.parquet")
        if (directory / name).is_file()
    }
    record = {"files": files, "alert": [], "windows": {}, "pages": {}}
    if "task.json" in files:
        task = h.get(directory / "task.json")
        require(task["task_id"] == directory.name)
        record.update(
            alert=names([task["alert_entity"]["entity_name"]]), windows=windows(task)
        )
        for label, window in record["windows"].items():
            record["pages"][label] = observe(db, directory, window)
    return record


def collect(folder):
    import duckdb

    ids = sample(h.get(folder / "answer_key/mapping.json"))
    with duckdb.connect(
        config={
            "threads": 2,
            "memory_limit": "512MB",
            "autoinstall_known_extensions": False,
            "autoload_known_extensions": False,
        }
    ) as db:
        data = {k: read_case(db, folder / "cases" / k) for k in sorted(ids)}
    return {
        "version": REVISION,
        "source": fingerprint(folder / "answer_key/mapping.json"),
        "observed": data,
    }
