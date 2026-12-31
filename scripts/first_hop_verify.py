"""R398. Independent first-hop accounting on fixed voting traces in memory."""

from collections import Counter, defaultdict
from typing import NamedTuple

from scripts.path_summary import operation

_RANK = ("missing", "same", "paired", "direct", "ambiguous")
_WINDOWS = {"now": (-60, 0), "left": (None, 0), "right": (-60, 30), "all": (None, None)}
_US = 1_000_000


class _Span(NamedTuple):
    sid: str
    parent: str
    service: str | None
    method: str | None
    end: int
    vote: bool


def _present(value):
    return value is not None and bool(str(value).strip())


def _groups(data, names, end, target):
    import pyarrow.compute as pc

    # Prefilter only by error and completion. Recheck the exact voter in Python.
    finish = pc.add(data["startTime"], data["duration"])
    at = end * _US
    codes = data["statusCode"]
    bad = pc.and_(
        pc.not_equal(codes, 0), pc.or_(pc.less(codes, 200), pc.greater(codes, 399))
    )
    now = pc.and_(pc.greater_equal(finish, at - 60 * _US), pc.less(finish, at))
    keys = pc.unique(pc.filter(data["traceID"], pc.and_(bad, now)))
    subset = data.select(
        [
            "traceID",
            "spanID",
            "parentSpanID",
            "serviceName",
            "operationName",
            "statusCode",
        ]
    ).append_column("end", finish)
    subset = subset.filter(pc.is_in(data["traceID"], value_set=keys))
    groups = defaultdict(list)
    for tid, sid, pid, name, raw, code, stop in zip(
        *(col.to_pylist() for col in subset.columns), strict=True
    ):
        if not _present(tid) or stop is None:
            continue
        name = "frontend" if name == "frontendservice" else name
        method = operation(raw)
        offset = stop - at
        vote = bool(
            -60 * _US <= offset < 0
            and code is not None
            and code != 0
            and (code < 200 or code > 399)
            and method
            and method.partition("/")[0].rpartition(".")[2].lower() == target
        )
        groups[tid].append(
            _Span(sid, pid, name if name in names else None, method, offset, vote)
        )
    return [rows for rows in groups.values() if any(r.vote for r in rows)]


def _classify(rows, target, left, right):
    completed = [r for r in rows if right is None or r.end < right * _US]
    freq = Counter(r.sid for r in completed if _present(r.sid))
    window = [r for r in completed if left is None or r.end >= left * _US]
    unique = {r.sid: r for r in window if freq[r.sid] == 1}
    # A vote with a cyclic ancestry cannot be reached from any visible root.
    descendants = defaultdict(list)
    targets = defaultdict(list)
    for row in window:
        if row.service == target:
            targets[row.parent, row.method].append(row.sid)
        if row.sid in unique:
            descendants[row.parent].append(row.sid)
    stack = [sid for sid, row in unique.items() if row.parent not in unique]
    reachable = set()
    while stack:
        sid = stack.pop()
        reachable.add(sid)
        stack.extend(descendants.get(sid, ()))
    best = int(any(r.service == target for r in window))
    for voter in window:
        if not voter.vote:
            continue
        if voter.sid not in reachable:
            return "ambiguous"
        if voter.service == target:
            best = 3
        else:
            children = targets.get((voter.sid, voter.method), ())
            if len(children) > 1 or any(sid not in unique for sid in children):
                return "ambiguous"
            if children and voter.service:
                best = max(best, 2)
    return _RANK[best]


def check(data, names, end, ref, result):
    """Check four complete partitions. Each voting trace contributes exactly once."""
    target = ref["rpc"]["pick"]
    if target not in names:
        raise ValueError("R398 requires a unique mapped target")
    groups = _groups(data, names, end, target)
    if len(groups) != ref["rpc"]["votes"][target]:
        raise ValueError("R398 voting trace count mismatch")
    for key, bounds in _WINDOWS.items():
        counts = Counter(_classify(rows, target, *bounds) for rows in groups)
        if {kind: counts[kind] for kind in _RANK} != result["windows"][key]:
            raise ValueError(f"R398 trace classification mismatch in {key}")
    return True
