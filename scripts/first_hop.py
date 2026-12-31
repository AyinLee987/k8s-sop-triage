"""R398. Follow the original voting spans to their first receiver, holding votes fixed."""

from collections import Counter, defaultdict
from typing import NamedTuple

from scripts import dependency_windows as w

STATES = ("direct", "paired", "same", "missing", "ambiguous")
WINDOWS = {"now": (-60, 0), "left": (None, 0), "right": (-60, 30), "all": (None, None)}


class Row(NamedTuple):
    tid: str
    sid: str
    parent: str
    service: str | None
    method: str | None
    target: str | None
    end: float
    status: str


def status(code):
    if code is None:
        return "unknown"
    if code == 0 or 200 <= code <= 399:
        return "quiet"
    return "error" if code < 200 or code > 399 else "unknown"


def decide(group, votes, target, low, high):
    """A trace can vote more than once. Ambiguity precludes a firm absence claim."""
    done = [r for r in group if high is None or r.end < high * w.SECOND]
    count = Counter(r.sid for r in done)
    visible = [r for r in done if low is None or r.end >= low * w.SECOND]
    unique = {r.sid: r for r in visible if w.present(r.sid) and count[r.sid] == 1}
    flags = set()
    for v in votes:
        if v.sid not in unique:
            return "ambiguous"
        node = v
        visited = set()
        while node:
            if node.sid in visited:
                return "ambiguous"
            visited.add(node.sid)
            node = unique.get(node.parent)
        if v.service == target:
            flags.add("direct")
            continue
        matches = [
            r
            for r in visible
            if r.parent == v.sid and r.method == v.method and r.service == target
        ]
        if len(matches) > 1 or any(r.sid not in unique for r in matches):
            return "ambiguous"
        if matches and v.service:
            flags.add("paired")
    for name in ("direct", "paired"):
        if name in flags:
            return name
    return "same" if any(r.service == target for r in visible) else "missing"


def table(states):
    c = Counter(states.values())
    return {name: c[name] for name in STATES}


def controls(rows, anchors, used, target):
    # Use the same emitter and operation, keeping status-unavailable counts separate.
    out = []
    for service, method in sorted(anchors, key=lambda x: (x[0] or "", x[1])):
        categories = defaultdict(lambda: defaultdict(list))
        for tid, group in rows.items():
            if tid in used:
                continue
            for row in group:
                if (row.service, row.method) == (
                    service,
                    method,
                ) and -60 * w.SECOND <= row.end < 0:
                    categories[row.status][tid].append(row)
        control = {
            tid: decide(rows[tid], group, target, -60, 0)
            for tid, group in categories["quiet"].items()
        }
        counts = table(control)
        n = len(control)
        out.append(
            {
                "sender": service,
                "operation": method,
                "n": n,
                "unknown": len(categories["unknown"]),
                "error": len(categories["error"]),
                "states": counts,
                "pass": bool(service and n >= 10 and counts["paired"] * 5 >= 4 * n),
            }
        )
    return out


def project(rows, target, total, invisible):
    voters = {}
    methods = set()
    for tid, group in rows.items():
        eligible = [
            r
            for r in group
            if r.status == "error"
            and r.target == target
            and -60 * w.SECOND <= r.end < 0
        ]
        if eligible:
            voters[tid] = eligible
            methods.update((r.service, r.method) for r in eligible)
    w.base.need(len(voters) == total and total > 0)
    policies = {
        name: {t: decide(rows[t], v, target, *limits) for t, v in voters.items()}
        for name, limits in WINDOWS.items()
    }
    reference = policies["now"]
    count = {name: table(policy) for name, policy in policies.items()}
    changes = {
        name: dict(
            sorted(
                Counter(
                    reference[t] + ">" + value
                    for t, value in policy.items()
                    if reference[t] != value
                ).items()
            )
        )
        for name, policy in policies.items()
        if name != "now"
    }
    comparison = controls(rows, methods, set(voters), target)
    absent = count["now"]["missing"] == total
    return {
        "pick": target,
        "total": total,
        "windows": count,
        "changes": changes,
        "controls": comparison,
        "absent": absent,
        "strict": absent and all(x["pass"] for x in comparison),
        "invisible": invisible,
    }


def extract(data, names, end, ref):
    import pyarrow.compute as pc

    target = ref["rpc"]["pick"]
    w.base.need(target and target in names)
    stop = pc.subtract_checked(
        pc.add_checked(data["startTime"], data["duration"]), end * w.SECOND
    )
    inside = pc.and_(pc.greater_equal(stop, -60 * w.SECOND), pc.less(stop, 0))
    ids = pc.unique(data["traceID"].filter(inside))
    short = data.append_column("relative", stop).filter(
        pc.is_in(data["traceID"], value_set=ids)
    )
    cols = (
        "traceID",
        "spanID",
        "parentSpanID",
        "serviceName",
        "operationName",
        "relative",
        "statusCode",
    )
    by_trace = defaultdict(list)
    methods = {}
    invisible = True
    for tid, sid, p, svc, op, finish, code in zip(
        *(short[n].to_pylist() for n in cols), strict=True
    ):
        if not w.present(tid):
            continue
        if op not in methods:
            methods[op] = w.path_summary.operation(op), w.base.rpc.mapping(op, names)
        method, mapped = methods[op]
        name = "frontend" if svc == "frontendservice" else svc
        if name == target and -60 * w.SECOND <= finish < 0 and w.present(sid):
            invisible = False
        by_trace[tid].append(
            Row(
                tid,
                sid,
                p,
                name if name in names else None,
                method,
                mapped,
                finish,
                status(code),
            )
        )
    return project(by_trace, target, ref["rpc"]["votes"][target], invisible)
