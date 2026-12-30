"""Audit which low-cost cues were actually available in five archived investigations."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import NamedTuple

from scripts import history_live_receipts as live
from scripts import probe_timing_score as timing
from scripts import selective_probe_score as earlier
from triage import remediate
from triage.frontend_events import frontend_source
from triage.holmes_io import parse_object
from triage.log_time import timestamp_ns

h, need = timing.h, timing.need
NEW = timing.trial.CASES
OLD = "FL08"
START, END = "request started", "request complete"
ROUTES = {"product", "cart", "checkout"}


class Request(NamedTuple):
    start: int
    index: int
    end: int
    stop: int
    slow: bool
    ambient: bool
    route: str


def route(row):
    method, path = row.get("http.req.method"), row.get("http.req.path")
    if (
        method == "GET"
        and isinstance(path, str)
        and re.fullmatch("/product/[A-Z0-9]{10}", path)
    ):
        return "product"
    if method == "GET" and path == "/cart":
        return "cart"
    if method == "POST" and path == "/cart/checkout":
        return "checkout"
    return None


def logs(body):
    """Only the archived CLI log format with a separate container timestamp."""
    for i, line in enumerate(body.splitlines()):
        prefix, _, raw = line.partition(" ")
        stamp = timestamp_ns(prefix)
        need(stamp is not None)
        try:
            row = parse_object(raw)
        except (ValueError, RecursionError):
            # Do not silently skip a malformed second copy of a paired line.
            need(all(s not in raw for s in (START, END, "http.req.id")))
            row = None
        yield i, stamp, row


def pairs(body, first, last):
    need(first < last)
    by_id = defaultdict(list)
    stats = Counter()
    for i, _, row in logs(body):
        if row is None:
            stats["opaque_other"] += 1
            continue
        if row.get("message") not in (START, END):
            continue
        key = row.get("http.req.id")
        if not isinstance(key, str) or not key or key.strip() != key:
            stats["invalid_id"] += 1
            continue
        at = timestamp_ns(row.get("timestamp"))
        need(at is not None)
        by_id[key].append((i, at, row))
    accepted = []
    for key, group in by_id.items():
        if not any(first <= t <= last and route(obj) for _, t, obj in group):
            continue
        if len(group) != 2:
            stats["unpaired" if len(group) == 1 else "ambiguous"] += 1
            continue
        (i, start, left), (j, end, right) = group
        if (left["message"], right["message"]) != (START, END):
            stats["ambiguous"] += 1
            continue
        if not (first <= start <= last and first <= end <= last):
            stats["boundary"] += 1
            continue
        if not all(
            isinstance(left.get(k), str) and left[k] and left[k] == right.get(k)
            for k in ("http.req.path", "http.req.method", "session")
        ) or not all(frontend_source(v, namespace="boutique") for v in (left, right)):
            stats["inconsistent"] += 1
            continue
        session = left["session"]
        request = remediate._completed(right, key, session)
        if request.status != 200:
            stats["unsuccessful"] += 1
            continue
        if end < start:
            stats["reversed_clock"] += 1
        background = session in remediate.AMBIENT_SESSIONS or session.startswith(
            remediate.PROBE_SESSION_PREFIX
        )
        accepted.append(
            Request(start, i, end, j, request.took_ms > 1000, background, route(left))
        )
    return accepted, dict(stats)


def compress(items):
    by_start = sorted(items)
    by_end = sorted(items, key=lambda v: (v.end, v.stop))
    return {
        "n": len(items),
        "routes": dict(Counter(r.route for r in items)),
        "tied_starts": len(items) - len({p.start for p in items}),
        "slow": [i for i, r in enumerate(by_start, 1) if r.slow],
        "ambient": [i for i, r in enumerate(by_start, 1) if r.ambient],
        "completion_slow": [i for i, r in enumerate(by_end, 1) if r.slow],
    }


def is_front(op):
    return re.fullmatch(r"logs frontend-[a-z0-9]+-[a-z0-9]+(?: .*)?", op) is not None


def errors(calls):
    out = []
    for c in calls:
        if "digest" in c:
            continue
        op = c["op"]
        m = re.fullmatch(
            r"logs (cartservice|shippingservice|frontend)-[a-z0-9]+-[a-z0-9]+(?: .*)?",
            op,
        )
        need(
            m
            and c["code"] == 1
            and c["absent"]
            and "(NotFound)" in c["detail"]
            and "pods " in c["detail"]
        )
        good = [
            v for v in calls if "digest" in v and v["op"].startswith(f"logs {m[1]}-")
        ]
        out.append(
            {
                "step": c["n"],
                "service": m[1],
                "kind": "pod_not_found",
                "before": [v["n"] for v in good if v["n"] < c["n"]],
                "after": [v["n"] for v in good if v["n"] > c["n"]],
                "same_pod": [
                    v["n"] for v in good if v["op"].split()[1] == op.split()[1]
                ],
            }
        )
    return out


def page(seat, first, last):
    profile, _ = live.check_calls(seat)
    calls = [h.get(f) for f in sorted(seat.glob("[0-9][0-9].json"))]
    pages = [h.get(f) for f in sorted((seat / "observed").glob("[0-9][0-9].json"))]
    readable = [c for c in calls if "digest" in c]
    need(len(pages) == len(readable))
    result = {
        "calls": profile["calls"],
        "issues": errors(calls),
        "front": None,
        "receipt": h.digest(calls),
    }
    need(len(result["issues"]) == profile["failed"])
    for c, r in zip(readable, pages, strict=True):
        if not is_front(c["op"]) or set(r["args"]) != {"command"}:
            continue
        text = r["data"]
        need(c["digest"] == r["sha"] == live.checksum(text))
        stamps = [timestamp_ns(line.partition(" ")[0]) for line in text.splitlines()]
        if not stamps or None in stamps or not min(stamps) <= first <= max(stamps):
            continue
        items, stats = pairs(text, first, last)
        result["front"] = {
            "step": c["n"],
            "digest": r["sha"],
            "stats": stats,
            **compress(items),
        }
        break
    return result


def read(folder, row, paper):
    d = folder / row["slot"]
    obs = h.get(d / "obs.json")
    first, last = [
        timestamp_ns((d / n).read_text().strip()) for n in ("since", "until")
    ]
    need(first is not None and last is not None and first < last)
    need(remediate.describe(obs, checkout=True) in paper["ticket"])
    data = page(folder / "seats" / row["seats"]["A"], first, last)
    need(data["calls"] == paper["observed"]["queries"]["calls"])
    data["ticket"] = {p: obs[p + "_ms"] for p in ("p50", "p90", "p99")}
    return data


def recover(root):
    a = timing.audit
    f = root / a.FOLDER
    papers = a.complete(f)
    need(timing.trial.freeze(papers) == timing.load_inputs())
    rows = {r["case"]: read(f, r, papers[r["case"]]) for r in a.receipt(f)}
    old = earlier.sessions
    g = root / old.FRESH
    archive = old.audit.complete(g)
    need(old.freeze(archive) == earlier.load_inputs())
    (entry,) = [r for r in old.audit.receipt(g) if r["case"] == OLD]
    rows[OLD] = read(g, entry, archive[OLD])
    return rows
