"""R397. Verify window counts by trace and descend from roots to candidate edges."""

from collections import Counter, defaultdict
from functools import lru_cache
from itertools import groupby
from operator import itemgetter
from typing import NamedTuple

from scripts.path_summary import operation

_MAPS = ("seen", "proxy", "pairs", "linked", "earlier")
_TOTALS = (
    "n",
    "invalid",
    "duplicates",
    "missing_parent",
    "unmapped",
    "ambiguous_parents",
    "cyclic_pairs",
    "voter_ids",
)


class _Node(NamedTuple):
    parent: str
    service: str | None
    method: str | None
    target: str | None
    finish: int
    error: bool


def _ordered(data, until):
    """Retain earlier completions for ID multiplicity. Materialize Python rows in batches."""
    import pyarrow.compute as pc

    finish = pc.add(data["startTime"], data["duration"])
    fields = [
        "traceID",
        "spanID",
        "parentSpanID",
        "serviceName",
        "operationName",
        "statusCode",
    ]
    table = data.select(fields).append_column("finish", finish)
    table = table.filter(pc.less(finish, until)).sort_by([("traceID", "ascending")])
    for batch in table.to_batches(max_chunksize=16384):
        yield from zip(*(col.to_pylist() for col in batch.columns), strict=True)


def _valid(key):
    return key is not None and bool(str(key).strip())


def _graph(nodes, pick, tally):
    """One trace, one window. A node below a cycle cannot be reached from any root."""
    found = {field: set() for field in _MAPS}
    children = defaultdict(list)
    stack = []
    votes = set()
    for sid, node in nodes.items():
        if node.service:
            found["seen"].add(node.service)
        if node.target is None:
            tally["unmapped"] += 1
        elif node.service and node.service != node.target:
            found["proxy"].add(f"{node.service}>{node.target}")
        if pick and node.error and node.target == pick:
            votes.add(sid)
        if node.parent in nodes:
            children[node.parent].append(sid)
        else:
            tally["missing_parent"] += int(_valid(node.parent))
            stack.append((sid, None))
    tally["voter_ids"] += int(bool(votes))

    # The latest eligible voting ancestor is sufficient for a strict earlier-than test.
    latest = {}
    while stack:
        sid, witness = stack.pop()
        if sid in votes and (witness is None or nodes[sid].finish > witness):
            witness = nodes[sid].finish
        latest[sid] = witness
        stack.extend((child, witness) for child in children.get(sid, ()))

    for sid, descendants in children.items():
        parent = nodes[sid]
        if not (parent.service and parent.target and parent.service != parent.target):
            continue
        matching = [
            nodes[c]
            for c in descendants
            if nodes[c].service == parent.target and nodes[c].method == parent.method
        ]
        if len(matching) > 1:
            tally["ambiguous_parents"] += 1
        elif matching:
            if sid not in latest:
                tally["cyclic_pairs"] += 1
                continue
            child = matching[0]
            edge = f"{parent.service}>{child.service}"
            found["pairs"].add(edge)
            if parent.service == pick and latest[sid] is not None:
                found["linked"].add(edge)
                if child.error and child.finish < latest[sid]:
                    found["earlier"].add(edge)
    for field, distinct in found.items():
        tally[field].update(distinct)


def _rebuild(ordered, names, end, pick):
    names = set(names)
    left, split, right = ((end + offset) * 1_000_000 for offset in (-360, -60, 0))
    oldest = right

    @lru_cache(maxsize=2048)
    def parse(raw):
        method = operation(raw)
        target = method.split("/")[0].split(".")[-1].lower() if method else None
        return method, target if target in names else None

    def empty():
        return {**dict.fromkeys(_TOTALS, 0), **{f: Counter() for f in _MAPS}}

    history, alarm = empty(), empty()
    for tid, group in groupby(ordered, key=itemgetter(0)):
        seen = Counter()
        early, late = [], []
        for _, sid, parent, service, raw, code, finish in group:
            oldest = min(finish, oldest)
            valid = _valid(tid) and _valid(sid)
            if finish < left:
                if valid:
                    seen[sid] += 1
                continue
            tally, rows = (history, early) if finish < split else (alarm, late)
            tally["n"] += 1
            if not valid:
                tally["invalid"] += 1
                continue
            if service == "frontendservice":
                service = "frontend"
            error = code is not None and code != 0 and (code < 200 or code > 399)
            rows.append(
                (
                    sid,
                    _Node(
                        parent,
                        service if service in names else None,
                        *parse(raw),
                        finish,
                        error,
                    ),
                )
            )
        for rows, tally, target in ((early, history, None), (late, alarm, pick)):
            if not rows:
                continue
            seen.update(sid for sid, _ in rows)
            nodes = {sid: row for sid, row in rows if seen[sid] == 1}
            tally["duplicates"] += len(rows) - len(nodes)
            _graph(nodes, target, tally)
    history["full"] = oldest <= left
    history["coverage_us"] = max(0, split - max(left, oldest))
    return {"pick": pick, "history": history, "alarm": alarm}


def check(data, names, end, ref, result):
    """Check the same in-memory Arrow input, without opening any files or using labels."""
    rebuilt = _rebuild(_ordered(data, end * 1_000_000), names, end, ref["rpc"]["pick"])
    if rebuilt["pick"] != result["pick"]:
        raise ValueError("R397 inconsistent RPC selection")
    for window in ("history", "alarm"):
        for field, value in rebuilt[window].items():
            if value != result[window][field]:
                raise ValueError(f"R397 discrepancy in {window}.{field}")
    return True
