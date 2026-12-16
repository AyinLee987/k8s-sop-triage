"""One expansion per investigation. Replay smaller displays using only rows originally shown."""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

from triage import (
    log_handoff,
    log_pages,
    log_preview,
    log_severity,
    trajectory,
    visible_failures,
)

TAIL = 10


@dataclass(frozen=True, repr=False)
class _Page:
    pod: str
    target: int
    lines: tuple[str, ...]


def _pages(raw):
    trace = trajectory.review(raw)
    note = log_handoff.inspect(raw, trace)
    if not note:
        raise ValueError("cannot verify log history")
    accepted = {
        row["call"]: row
        for row in note["rows"]
        if row.get("service") == "frontend" and row.get("shown") and not row["multiple_containers"]
    }
    args = {}
    events = log_pages.reviewed_events(raw, trace, args, allow_abstain=True)
    if not events:
        raise ValueError("cannot verify log events")
    pages = []
    for event, body, _, counts in log_pages.validated_pages(raw, events, args, {"frontend"}):
        n = event["call"]
        if n not in accepted or not visible_failures._single_origin(body, args[n]):
            continue
        if tuple(accepted[n][k] for k in ("total", "shown", "available", "omitted")) != counts:
            raise ValueError("inconsistent page sizes")
        pod = args[n]["pod_name"]
        lines = tuple(s.removeprefix(f"{pod}/server: ") for s in body.splitlines())
        pages.append(_Page(pod, event["target"], lines))
    return pages, len(accepted) - len(pages)


def rank(sizes, hints):
    """Freeze three policies from page sizes and level signals. Preserve every tie."""
    if len(sizes) != len(hints) or any(type(n) is not int or n < 0 for n in sizes):
        raise ValueError("invalid sizes")
    if any(h is not None and type(h) is not bool for h in hints):
        raise ValueError("invalid hint")
    pool = tuple(i for i, n in enumerate(sizes) if n)
    marked = tuple(i for i in pool if hints[i] is True)
    use = marked if all(hints[i] is not None for i in pool) else ()

    def largest(indices):
        limit = max((sizes[i] for i in indices), default=0)
        return tuple(i for i in indices if sizes[i] == limit)

    return {"random": pool, "size": largest(pool), "severity": largest(use or pool)}


def _outcomes(pages, tail):
    """Collect both sides independently. Check duplicate identities across the entire investigation."""
    identities, facts, conflicts = {}, {}, set()
    heads, tails = [], []
    for p in pages:
        for parts, lines in ((heads, p.lines[:-tail]), (tails, p.lines[-tail:])):
            matches = visible_failures._collect("\n".join(lines), p.pod, p.target, identities, facts, conflicts)
            parts.append({req for req, kinds in matches.items() if "request complete" in kinds})
    failures = set()
    for (req, kind), row in facts.items():
        if kind != "request complete" or req in conflicts:
            continue
        status = row.get("http.resp.status")
        if type(status) in (str, int) and str(status) in log_preview.HTTP_ERRORS:
            failures.add(req)
    seen = failures.intersection(set().union(*tails))
    novel = [(head & failures) - seen for head in heads]
    return novel, len(seen), len(conflicts)


def _mean(values, indices):
    return Fraction(sum(values[i] for i in indices), len(indices) or 1)


def evaluate(pages, *, tail=TAIL, compare_visible=False):
    if type(tail) is not int or tail <= 0:
        raise ValueError("invalid display size")
    sizes = [max(0, len(p.lines) - tail) for p in pages]
    hints = [(log_severity.summarize(p.lines[:-tail]) or {}).get("hint") for p in pages]
    frozen = rank(sizes, hints)
    if compare_visible:
        visible = [(log_severity.summarize(p.lines[-tail:]) or {}).get("hint") for p in pages]
        frozen["visible"] = rank(sizes, visible)["severity"]
    novel, seen, conflicts = _outcomes(pages, tail)
    hits = [bool(v) for v in novel]
    result = {
        "pages": len(pages),
        "candidates": len(frozen["random"]),
        "alert": sum(h is True for h in hints),
        "unknown": sum(hints[i] is None for i in frozen["random"]),
        "seen_5xx": seen,
        "new_5xx": len(set().union(*novel)),
        "conflicts": conflicts,
        "hit_pages": sum(hits),
        "oracle": int(any(hits)),
        "changed": frozen["size"] != frozen["severity"],
    }
    for method, choices in frozen.items():
        result[method] = {
            "choices": len(choices),
            "hit": str(_mean(hits, choices)),
            "lines": str(_mean(sizes, choices)),
        }
        if compare_visible:
            result[method]["requests"] = str(_mean([len(v) for v in novel], choices))
    return result


def replay(raw):
    pages, skipped = _pages(raw)
    return {**evaluate(pages), "skipped": skipped}


def summarize(results):
    rows = list(results)
    if not rows:
        raise ValueError("no investigations")
    totals = {
        key: sum(r[key] for r in rows)
        for key in (
            "pages",
            "candidates",
            "alert",
            "unknown",
            "seen_5xx",
            "new_5xx",
            "conflicts",
            "hit_pages",
            "oracle",
            "changed",
            "skipped",
        )
    }
    totals.update(
        runs=len(rows),
        empty=sum(not r["candidates"] for r in rows),
        single=sum(r["candidates"] == 1 for r in rows),
    )
    extended = "visible" in rows[0]
    if any(("visible" in row) != extended for row in rows):
        raise ValueError("inconsistent replay methods")
    methods = ("random", "size", "severity")
    for method in methods + (("visible",) if extended else ()):
        totals[method] = {
            "ties": sum(r[method]["choices"] > 1 for r in rows),
            **{k: str(sum(Fraction(r[method][k]) for r in rows)) for k in ("hit", "lines")},
        }
        if extended:
            totals[method]["requests"] = str(sum(Fraction(r[method]["requests"]) for r in rows))
    deltas = [Fraction(r["severity"]["hit"]) - Fraction(r["size"]["hit"]) for r in rows]
    totals.update(
        better=sum(d > 0 for d in deltas), same=sum(not d for d in deltas), worse=sum(d < 0 for d in deltas)
    )
    return totals
