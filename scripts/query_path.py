"""R419. Measure query time within a single HTTP request before any attribution."""

import re
from collections import Counter, defaultdict
from io import BytesIO

from scripts import leading_name as sample
from scripts import ticket_trace as source

h, need = source.h, source.need
DOC = source.DOC.with_name("QUERY_PATH.json")
DIGEST = "ac278ce5c8cf5725186176fef48bae9915ee8d52f4646caf1400100d4bf9f273"
CAP = 480 * 2**20
SECOND = 10**6
COLUMNS = [
    "traceID",
    "spanID",
    "parentSpanID",
    "serviceName",
    "operationName",
    "startTime",
    "duration",
]
HTTP = re.compile(r"^(GET|POST|DELETE|PUT|OPTIONS|PATCH|HEAD) /")


def valid(key):
    return key is not None and bool(str(key).strip())


def end(row):
    return row[5] + row[6]


def window(finish, cut):
    if cut - 600 * SECOND <= finish < cut:
        return 0
    if cut <= finish < cut + 60 * SECOND:
        return 1
    return None


def inside(x, y):
    """The complete interval of x lies inside y."""
    return y[5] <= x[5] <= end(x) <= end(y)


def ascend(row, index, duplicates):
    seen = set()
    while True:
        key = row[:2]
        if not all(map(valid, key)) or row[6] < 0:
            return None, "invalid"
        if key in duplicates:
            return None, "duplicate"
        if key in seen:
            return None, "cycle"
        seen.add(key)
        if HTTP.match(row[4] or ""):
            return key, "paired"
        parent = (row[0], row[2])
        if parent in duplicates:
            return None, "duplicate"
        if not valid(row[2]) or parent not in index:
            return None, "missing"
        up = index[parent]
        if up[3] != row[3]:
            return None, "boundary"
        if not inside(row, up):
            return None, "timing"
        row = up


def union(spans):
    total = 0
    last = None
    overlap = False
    for start, stop in sorted(spans):
        need(start <= stop)
        if last is None:
            last = start
        overlap |= start < last
        total += max(0, stop - max(start, last))
        last = max(last, stop)
    return total, overlap


def outer(http, index, duplicates, children, cut, w):
    key = http[0], http[2]
    if not valid(http[2]) or key not in index:
        return "missing", None
    if key in duplicates:
        return "duplicate", None
    up = index[key]
    if up[3] == http[3] or not valid(up[3]):
        return "service", None
    if (up[4] or "").split(" ", 1)[0] != http[4].split(" ", 1)[0]:
        return "verb", None
    if children[key] != 1:
        return "multiple", None
    if not inside(http, up):
        return "timing", None
    if window(up[5], cut) != w or window(end(up), cut) != w:
        return "cross", None
    return "paired", up[6] - http[6]


def p90(values):
    return sorted(values)[(9 * len(values) - 1) // 10] if values else None


def report(group):
    return {
        "requests": len(group),
        "traces": len({g["trace"] for g in group}),
        "hits": sum(g["hits"] for g in group),
        "multiple": sum(g["size"] > 1 for g in group),
        "overlap": sum(g["overlap"] for g in group),
        "outer": dict(Counter(g["outer"] for g in group)),
        "p90_us": {
            k: p90([g[k] for g in group if g[k] is not None])
            for k in ("http", "query", "rest", "difference")
        },
    }


def extract(rows, leader, cut, check=None, observe=None):
    """Select the nearest same-service HTTP ancestor. Retain all unpaired observations."""
    index = {}
    duplicates = set()
    children = Counter()
    for r in rows:
        key = r[:2]
        if key in index:
            duplicates.add(key)
        index[key] = r
        if HTTP.match(r[4] or ""):
            children[r[0], r[2]] += 1
    queries = defaultdict(list)
    counts = [Counter(), Counter()]
    singles = [[], []]
    for r in rows:
        if r[3] != leader[0] or not (r[4] or "").startswith("find "):
            continue
        w = window(end(r), cut)
        if w is None:
            continue
        key, reason = ascend(r, index, duplicates)
        if key is not None:
            root = index[key]
            if window(root[5], cut) != w or window(end(root), cut) != w:
                key, reason = None, "cross"
        match = r[3:5] == leader
        if match:
            counts[w][reason] += 1
            singles[w].append(r[6])
        if key is not None:
            queries[key].append((r, match))
    computed = {}
    groups = defaultdict(lambda: [[], []])
    for key, items in queries.items():
        hits = sum(x for _, x in items)
        if not hits:
            continue
        http = index[key]
        w = window(end(http), cut)
        covered, overlap = union((r[5], end(r)) for r, _ in items)
        need(0 <= covered <= http[6])
        computed[key] = [w, hits, covered]
        kind, diff = outer(http, index, duplicates, children, cut, w)
        groups[http[4]][w].append(
            {
                "http": http[6],
                "hits": hits,
                "query": covered,
                "rest": http[6] - covered,
                "size": len(items),
                "trace": http[0],
                "outer": kind,
                "difference": diff,
                "finish": end(http) - cut,
                "caller": index[http[0], http[2]][3] if kind == "paired" else None,
                "overlap": overlap,
            }
        )
    if check:
        check(rows, leader, cut, computed)
    best = min(
        (k for k in groups if groups[k][0]),
        key=lambda k: (-len(groups[k][0]), k),
        default=None,
    )
    records = []
    for w in [0, 1]:
        all_requests = [r for sides in groups.values() for r in sides[w]]
        complete = report(all_requests)
        need(complete["hits"] == counts[w]["paired"])
        records.append(
            {
                "n": len(singles[w]),
                "find_p90_us": p90(singles[w]),
                "links": dict(counts[w]),
                "all": complete,
                "selected": report(groups[best][w] if best else []),
            }
        )
    if observe and best:
        observe(groups[best])
    return {
        "interfaces": len(groups),
        "operation": source.tt.safe_name(best, 0) if best else None,
        "windows": records,
        "ready": qualifies(records),
    }


def qualifies(records):
    return all(
        v["n"] > 0
        and v["links"].get("paired", 0) * 5 >= v["n"] * 4
        and v["selected"]["requests"] >= minimum
        for v, minimum in zip(records, (100, 20), strict=True)
    )


def related(table, leader, cut):
    """Keep whole traces, including parents that finish outside the scoring window."""
    import pyarrow.compute as pc

    finish = pc.add(table["startTime"], table["duration"])
    mask = pc.and_(
        pc.and_(
            pc.equal(table["serviceName"], leader[0]),
            pc.equal(table["operationName"], leader[1]),
        ),
        pc.and_(
            pc.greater_equal(finish, cut - 600 * SECOND),
            pc.less(finish, cut + 60 * SECOND),
        ),
    )
    ids = pc.unique(pc.filter(table["traceID"], mask))
    short = table.filter(pc.is_in(table["traceID"], value_set=ids))
    rows = []
    for part in short.to_batches(max_chunksize=16384):
        for r in zip(*(col.to_pylist() for col in part.columns), strict=True):
            stamp, duration = int(r[5]), int(r[6])
            need(stamp == r[5] and duration == r[6] and duration >= 0)
            rows.append((*r[:5], stamp, duration))
    return rows


def roster():
    old = sample.verified()
    evidence = source.verified()
    return {k: evidence[k]["trace"][0] for k in sorted(old["groups"])}


def validate(packet):
    leads = roster()
    need(
        packet["sources"] == [sample.DIGEST, source.DIGEST]
        and packet["cases"].keys() == leads.keys()
    )
    for k, record in packet["cases"].items():
        for stats, old in zip(record["windows"], leads[k][2:4], strict=True):
            need(stats["n"] == old[0] == sum(stats["links"].values()))
            need(stats["links"].get("paired", 0) == stats["all"]["hits"])
            for name in ("all", "selected"):
                part = stats[name]
                need(
                    part["traces"]
                    <= part["requests"]
                    == sum(part["outer"].values())
                    <= part["hits"]
                )
                need(part["hits"] <= stats["all"]["hits"])
        need(record["ready"] == qualifies(record["windows"]))
    n = sum(v["ready"] for v in packet["cases"].values())
    need(n == packet["count"] and packet["advance"] == (n >= 7))
    return packet


def collect(progress=None, observe=None):
    import pyarrow.parquet as pq

    from scripts import query_path_check

    leads = roster()
    reader = source.tt.Reader()
    reader.remaining = CAP - (source.tt.CAP - reader.remaining)
    keys, meta = source.t.prefix.load_index(reader, ["n_traces", "inject_time"])
    need(h.digest(keys) == source.t.prefix.verified()["order"])
    names = {k: keys[k] + "/traces.parquet" for k in leads}
    sizes = {k: reader.files[name][0] for k, name in names.items()}
    need(sum(sizes.values()) <= reader.remaining)
    records = {}
    for k, name in names.items():
        leader = tuple(leads[k][:2])
        cut = int(meta.at[keys[k], "inject_time"]) * SECOND
        table = pq.read_table(BytesIO(reader.parquet(name)), columns=COLUMNS)
        need(table.num_rows == meta.at[keys[k], "n_traces"])
        rows = related(table, leader, cut)
        del table
        record = extract(
            rows,
            leader,
            cut,
            query_path_check.check,
            (lambda pair, key=k: observe(key, pair)) if observe else None,
        )
        del rows
        need([v["n"] for v in record["windows"]] == [r[0] for r in leads[k][2:4]])
        records[k] = record
        if progress:
            progress(k, record, reader.remaining)
    n = sum(r["ready"] for r in records.values())
    return validate(
        {
            "sources": [sample.DIGEST, source.DIGEST],
            "trace_bytes": sum(sizes.values()),
            "cases": records,
            "count": n,
            "advance": n >= 7,
        }
    )


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    return validate(data)


if __name__ == "__main__":
    packet = verified()
    print(packet["count"], packet["trace_bytes"])
    for k, r in packet["cases"].items():
        print(
            k,
            r["ready"],
            r["operation"],
            [
                (w["n"], w["links"], w["selected"]["requests"], w["selected"]["outer"])
                for w in r["windows"]
            ],
        )
