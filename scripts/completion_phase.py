"""R265. Look for repeatable completion phases without recovering a private task clock."""

from __future__ import annotations

from collections import Counter, defaultdict
from math import cos, sin, tau
from pathlib import Path
from typing import NamedTuple

from scripts import handoff_endpoint_coverage as coverage
from scripts import nic_ablation_score as a

m, h, need = coverage.m, a.h, a.need
f = m.front
DOC = a.DOC.with_name("COMPLETION_PHASE.json")
DIGEST = "7fea89216320784e625a197b0f3be7fe8d1946d4ea3ce335c8bbf4c4582560a3"
PERIODS = (97, 100, 103)
THRESHOLDS = (0, 50, 180)


class Row(NamedTuple):
    end: int
    ms: int
    begin: int | None


def vector(stamps, period):
    need(stamps and type(period) is int and period > 0)
    ns = period * m.MS
    return sum(
        complex(cos(tau * (t % ns) / ns), sin(tau * (t % ns) / ns)) for t in stamps
    ) / len(stamps)


def phase(rows):
    if not rows:
        return {"n": 0, "test": None}
    group = sorted(rows, key=lambda r: r.end)
    ends = [r.end for r in group]
    starts = [r.begin if r.begin is not None else r.end - r.ms * m.MS for r in group]
    estimated = [r.end - r.ms * m.MS for r in group]
    vals = [abs(vector(ends, p)) for p in PERIODS]
    start = abs(vector(starts, 100))
    lower = len(ends) // 2
    projection = None
    if lower:
        first = vector(ends[:lower], 100)
        if abs(first) > 1e-12:
            projection = (vector(ends[lower:], 100) * first.conjugate()).real / abs(
                first
            )
    span = ends[-1] - ends[0]
    decision = None
    if len(ends) >= 30 and span >= 10 * m.SEC:
        decision = (
            vals[1] >= 0.30
            and vals[1] - max(start, vals[0], vals[2]) >= 0.15
            and projection is not None
            and projection >= 0.20
        )
    return {
        "n": len(rows),
        "span_ms": span // m.MS,
        "direct": sum(r.begin is not None for r in rows),
        "end": [round(v, 6) for v in vals],
        "start": round(start, 6),
        "estimated": round(abs(vector(estimated, 100)), 6),
        "projection": round(projection, 6) if projection is not None else None,
        "test": decision,
    }


def beginning(done, items):
    if not items:
        return None, "absent"
    if len(items) > 1:
        return None, "duplicate"
    start = items[0]
    if not f.frontend_source(start, namespace="boutique") or any(
        done.get(k) != start.get(k) or not done.get(k)
        for k in ("http.req.id", "http.req.path", "http.req.method", "session")
    ):
        return None, "context"
    a = f.timestamp_ns(start.get("timestamp"))
    b = f.timestamp_ns(done.get("timestamp"))
    if (
        a is None
        or b is None
        or not 0 <= b - a - done["http.resp.took_ms"] * m.MS < m.MS
    ):
        return None, "time"
    return a, "matched"


def pair(lines):
    seen = defaultdict(list)
    starts = defaultdict(list)
    forbidden = set()
    for line in lines:
        try:
            v = f.parse_object(line)
        except (ValueError, RecursionError):
            forbidden.update(f.ambiguous_ids(line, (f._DONE,)))
            continue
        ident = v.get("http.req.id")
        if not isinstance(ident, str) or not ident:
            continue
        if v.get("message") == f._DONE:
            seen[ident].append(v)
        elif v.get("message") == m.impact.strict.START:
            starts[ident].append(v)
    users, _, _, dup, invalid, _ = f.remediate._window("\n".join(lines))
    out = []
    reason = []
    for e in users:
        key = e.request_id
        if (
            not key
            or len(seen[key]) != 1
            or key in forbidden
            or e.end_ns is None
            or not f.frontend_source(seen[key][0], namespace="boutique")
        ):
            continue
        need(e.took_ms == int(e.took_ms))
        begin, state = beginning(seen[key][0], starts[key])
        out.append(Row(e.end_ns, int(e.took_ms), begin))
        reason.append(state)
    return (
        out,
        reason,
        {"excluded": len(users) - len(out), "duplicate": dup, "invalid": invalid},
    )


def describe(items, reasons, flags):
    need(len(items) == len(reasons))
    return {
        "starts": dict(Counter(reasons)),
        "issues": flags,
        "cuts": {str(t): phase([v for v in items if v.ms >= t]) for t in THRESHOLDS},
    }


def lab_samples(root):
    need(coverage.recover(root) == coverage.check())
    for k in (201, 233, 250):
        folder = root / f"isolated{k}"
        for row in h.get(folder / "roster.json"):
            scene = folder / row["slot"]
            obs = h.get(scene / "obs.json")
            raw = (scene / "front.txt").read_text(encoding="utf8")
            origin = f.timestamp_ns(obs["since"])
            elapsed = m.read_events(raw, origin)
            entries, why, flags = pair(
                [line.partition(" ")[2] for line in raw.splitlines()]
            )
            need(not any(flags.values()) and len(elapsed) == len(entries))
            need(
                all(
                    x.application + origin == v.end and x.ms == v.ms
                    for x, v in zip(elapsed, entries, strict=True)
                )
            )
            picks = [i for i, x in enumerate(elapsed) if x.container >= 0][
                : obs["requests"]
            ]
            need(len(picks) == obs["requests"])
            yield (
                str(k) + row["case"],
                [entries[i] for i in picks],
                [why[i] for i in picks],
                flags,
            )


def early_samples():
    a.check()
    for k, x, _ in a.m.redecision.histories():
        if k not in a.q.CASES:
            continue
        _ticket, pages, _ = a.q.selection(x)
        offsets = a.ranges(x, pages, k)
        (p,) = [
            v["issued"]
            for v in a.m.redecision.redecision.evidence(x[:-1])["events"]
            if v["issued"] in pages
            and v["tool"] == "fetch_pod_logs"
            and a.m.parse_object(v["arguments"])["pod_name"].startswith("frontend-")
        ]
        need(offsets[p] is not None)
        raw = pages[p][1][offsets[p] :]
        yield k, *pair(raw.splitlines())


def recover(root):
    out = {
        k: describe(rows, reasons, flags)
        for k, rows, reasons, flags in [*lab_samples(root), *early_samples()]
    }
    need(len(out) == 12)
    return out


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    return data


if __name__ == "__main__":
    from argparse import ArgumentParser

    p = ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path)
    opts = p.parse_args()
    if opts.root:
        need(recover(opts.root.resolve()) == check())
    print(h.encode(check()))
