"""R397. Count historical call directions and actual ancestry in a later error burst."""

from collections import Counter, defaultdict
from typing import NamedTuple

from scripts import first_alert as base
from scripts import path_summary

SECOND = 1_000_000


class Span(NamedTuple):
    tid: str
    sid: str
    parent: str
    service: str | None
    method: str | None
    target: str | None
    stop: int
    failed: bool


def present(s):
    return s is not None and bool(str(s).strip())


def counts(table):
    return {k: len(v) for k, v in sorted(table.items())}


def ancestry(start, unique, voters):
    """Walk UP from the candidate edge. An unrelated sibling is never evidence."""
    visited = set()
    row = start
    found = []
    while row is not None:
        if row.sid in visited:
            return [], True
        visited.add(row.sid)
        key = (row.tid, row.sid)
        if key in voters:
            found.append(row.stop)
        row = unique.get((row.tid, row.parent)) if present(row.parent) else None
    return found, False


def window(rows, earlier_ids, *, pick=None):
    """rows contains only completions in this window. Earlier IDs are used for uniqueness only."""
    valid = [r for r in rows if present(r.tid) and present(r.sid)]
    freq = Counter((r.tid, r.sid) for r in valid)
    unique = {
        (r.tid, r.sid): r
        for r in valid
        if freq[r.tid, r.sid] == 1 and (r.tid, r.sid) not in earlier_ids
    }
    seen, proxy, pairs, linked, earlier = [defaultdict(set) for _ in range(5)]
    missing = unmapped = 0
    children = defaultdict(list)
    voters = set()
    for key, row in unique.items():
        if row.service:
            seen[row.service].add(row.tid)
        if not row.target:
            unmapped += 1
        if row.target and row.service and row.service != row.target:
            proxy[row.service + ">" + row.target].add(row.tid)
        if pick and row.failed and row.target == pick:
            voters.add(key)
        if not present(row.parent):
            continue
        pid = row.tid, row.parent
        p = unique.get(pid)
        if not p:
            missing += 1
        elif (
            p.service
            and row.service
            and p.service != row.service
            and p.method
            and p.method == row.method
            and row.target == row.service
        ):
            children[pid].append(row)
    multiple = cycles = 0
    for pid, seq in children.items():
        if len(seq) != 1:
            multiple += 1
            continue
        p = unique[pid]
        child = seq[0]
        times, cycle = ancestry(p, unique, voters)
        if cycle:
            cycles += 1
            continue
        edge = p.service + ">" + child.service
        pairs[edge].add(p.tid)
        if times and p.service == pick:
            linked[edge].add(p.tid)
            if child.failed and child.stop < max(times):
                earlier[edge].add(p.tid)
    return {
        "n": len(rows),
        "invalid": len(rows) - len(valid),
        "duplicates": len(valid) - len(unique),
        "missing_parent": missing,
        "unmapped": unmapped,
        "ambiguous_parents": multiple,
        "cyclic_pairs": cycles,
        "seen": counts(seen),
        "proxy": counts(proxy),
        "pairs": counts(pairs),
        "voter_ids": len({t for t, _ in voters}),
        "linked": counts(linked),
        "earlier": counts(earlier),
    }


def extract(data, names, end, ref):
    import pyarrow.compute as pc

    ends = pc.add_checked(data["startTime"], data["duration"])
    at = end * SECOND
    stop = pc.subtract_checked(ends, at)
    oldest = pc.min(stop).as_py()
    low = -360 * SECOND
    split = -60 * SECOND
    earlier = data.select(["traceID", "spanID"]).filter(pc.less(stop, low))
    past = set(zip(*(col.to_pylist() for col in earlier.columns), strict=True))
    alert = ref["rpc"]["pick"]
    within = pc.and_(pc.greater_equal(stop, low), pc.less(stop, 0))
    short = data.append_column("relative", stop).filter(within)
    cols = (
        "traceID",
        "spanID",
        "parentSpanID",
        "serviceName",
        "operationName",
        "relative",
        "statusCode",
    )
    methods = {}
    hist, alarm = [], []
    for t, s, p, svc, op, finish, code in zip(
        *(short[n].to_pylist() for n in cols), strict=True
    ):
        if op not in methods:
            methods[op] = path_summary.operation(op), base.rpc.mapping(op, names)
        canonical, target = methods[op]
        name = "frontend" if svc == "frontendservice" else svc
        failed = code is not None and code != 0 and (code < 200 or code > 399)
        dest = hist if finish < split else alarm
        dest.append(
            Span(
                t,
                s,
                p,
                name if name in names else None,
                canonical,
                target,
                finish,
                failed,
            )
        )
    start = window(hist, past)
    start.update(
        full=oldest <= low, coverage_us=min(300 * SECOND, max(0, split - oldest))
    )
    past.update((r.tid, r.sid) for r in hist)
    found = window(alarm, past, pick=alert)
    observed = base.ballot(
        [
            (r.stop, r.tid, r.service, r.target)
            for r in alarm
            if r.failed and present(r.tid)
        ],
        3,
    )
    base.need(
        observed == ref["rpc"] and found["voter_ids"] <= observed["votes"].get(alert, 0)
    )
    return {"pick": alert, "history": start, "alarm": found}
