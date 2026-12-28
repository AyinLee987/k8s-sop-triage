"""Audited numeric projections of one shared frontend log window.

The actor sees only the staged numeric evidence and instructions. The collector
emits counts in the fixed six-route order without any raw log or timestamp.
"""

from __future__ import annotations

from scripts import frontend_filter_trial as filters
from triage import route_counts

need = filters.need
CART = ("GET /cart", "POST /cart")
FIELDS = ("view", "add")
INDEX = tuple(filters.LABELS.index(name) for name in CART)


def capacities(row):
    need(set(row) == {"before", "after", "users"}, "fields")
    for values in row.values():
        need(
            len(values) == 6 and all(type(n) is int and n >= 0 for n in values),
            "counts",
        )
    before, after = row["before"], row["after"]
    need(all(a <= b for a, b in zip(after, before, strict=True)), "stage")
    caps = list(after)
    caps[INDEX[0]] -= after[INDEX[1]]
    need(all(a <= b for a, b in zip(row["users"], caps, strict=True)), "population")
    return caps


def projection(row, known):
    """Known exclusion and global total suffice to infer one or both counts."""
    need(known in FIELDS, "unknown field")
    caps = capacities(row)
    i = INDEX[FIELDS.index(known)]
    return {
        "before": row["before"],
        "after": row["after"],
        "total": sum(row["users"]),
        "field": known,
        "excluded": caps[i] - row["users"][i],
    }


def feasible(public):
    """No hidden denominators. Exhibit a feasible integer assignment at each endpoint."""
    caps = capacities(
        {"before": public["before"], "after": public["after"], "users": [0] * 6}
    )
    i = INDEX[FIELDS.index(public["field"])]
    j = next(k for k in INDEX if k != i)
    total, excluded = public["total"], public["excluded"]
    need(
        type(total) is int
        and total >= 0
        and type(excluded) is int
        and 0 <= excluded <= caps[i],
        "tally",
    )
    known = caps[i] - excluded
    rem = total - known
    others = [k for k in range(6) if k not in INDEX]
    low = max(0, rem - sum(caps[k] for k in others))
    high = min(caps[j], rem)
    need(low <= high, "inconsistent")
    samples = []
    for x in (low, high):
        q = [0] * 6
        q[i], q[j] = known, x
        left = rem - x
        for k in others:
            q[k] = min(caps[k], left)
            left -= q[k]
        need(left == 0 and sum(q) == total, "assignment")
        samples.append(q)
    return samples


def window(api, pod, lines, end):
    s = filters.S
    chunk = [(t, line) for t, line in lines if (end - 195) * s < t <= (end + 30) * s]
    core = {i for i, (t, _) in enumerate(chunk) if (end - 165) * s < t <= end * s}
    content = [line.split(" ", 1)[1] for _, line in chunk]
    body = "\n".join(x for i, x in enumerate(content) if i in core) + "\n"
    ref, table = filters.baseline(body, end)
    need(table["other"][0] == 0, "unlisted user request")
    rows = [filters.completion(x) for x in content]
    labeled = "\n".join(f"[{pod}/server] {line}" for _, line in chunk)
    logs = api._parse_kubectl_logs(None, labeled).logs
    need(
        len(logs) == len(rows)
        and all(
            log.timestamp_ms and log.content == x
            for log, x in zip(logs, content, strict=True)
        ),
        "parser",
    )
    groups = {name: set() for name in filters.LABELS}
    seen = set()
    for i in core:
        if rows[i] is None:
            continue
        key, method, path = rows[i]
        if path == "/cart":
            need(method in ("GET", "POST"), "cart method")
        name = filters.route(method, path)
        if name == "other":
            continue
        need(key and key not in seen, "duplicate")
        if key in ref:
            need(name == ref[key][0], "changed label")
        seen.add(key)
        groups[name].add(i)
    need(set(ref) <= seen, "coverage")
    result = {"before": [], "after": [], "users": []}
    for label, pattern in route_counts.ROUTES.items():
        before, after = filters.match(api, logs, pod, end, pattern)
        expected = groups[label]
        if label == CART[0]:
            expected = expected | groups[CART[1]]
        need(after == expected == before & core, "window or predicate mismatch")
        result["before"].append(len(before))
        result["after"].append(len(after))
        result["users"].append(table[label][0])
    for name in FIELDS:
        left, right = feasible(projection(result, name))
        need(left != right, "degenerate")
    return result


def trial(api, run):
    pod, lines, ends = filters.read_windows(run)
    out = []
    for end in ends:
        try:
            out.append(window(api, pod, lines, end))
        except ValueError:
            out.append(None)
    return out
