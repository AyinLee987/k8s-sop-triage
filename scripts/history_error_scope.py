"""R248. Mark dated request errors, leaving all completion counts untouched."""

from __future__ import annotations

import re
from collections import Counter
from itertools import pairwise
from typing import NamedTuple

from scripts import history_failure_scope as a
from triage import cart_request_review as c
from triage import visible_failures as vf
from triage.frontend_events import error_level
from triage.frontend_failures import _AMBIENT, _ROUTES
from triage.traffic_scope import is_health

need, h = a.need, a.h


class View(NamedTuple):
    baseline: a.Frame
    pending: dict[str, a.Row]
    rejects: Counter


def status(row, start):
    session = row.get("session")
    route, path = row.get("http.req.method"), row.get("http.req.path")
    if not (
        isinstance(session, str)
        and vf._ID.fullmatch(session)
        and isinstance(path, str)
        and isinstance(route, str)
    ):
        return "invalid"
    if (
        is_health(path, session)
        or session in _AMBIENT
        or session.lower().startswith("b05e0001-")
    ):
        return "background"
    if (route, path) not in _ROUTES and not (
        route == "GET" and re.fullmatch(r"/product/[A-Z0-9]{10}", path)
    ):
        return "route"
    if (
        not error_level(row, required=True)
        or not isinstance(row.get("error"), str)
        or not row["error"].strip()
    ):
        return "invalid"
    stamp = a.timestamp_ns(row.get("timestamp"))
    if stamp is None:
        return "undated"
    if start is not None:
        began = a.timestamp_ns(start.get("timestamp"))
        if began is None or began > stamp:
            return "order"
    return "eligible"


def select(index, estimate):
    pages, facts, conflicts = index
    found = {}
    rejected = Counter()
    seen = set()
    for pos, page, _ in pages:
        for key, kinds in page.items():
            if vf._ERROR not in kinds or key in seen:
                continue
            seen.add(key)
            if key in conflicts:
                rejected["conflict"] += 1
                continue
            if (key, vf._DONE) in facts:
                rejected["completion_present"] += 1
                continue
            row = facts[key, vf._ERROR]
            state = status(row, facts.get((key, vf._START)))
            if state != "eligible":
                rejected[state] += 1
                continue
            stamp = a.timestamp_ns(row["timestamp"])
            if stamp >= estimate - a.MARGIN:
                rejected["not_early"] += 1
                continue
            found[key] = a.Row(pos["issued"], kinds[vf._ERROR], stamp)
    need(len(found) + sum(rejected.values()) == len(seen))
    return found, rejected


def observe(prefix):
    baseline = a.observe(prefix)
    arrivals = a.tool_coach._arrivals(prefix, latest_only=False)
    index = c._read_pages(arrivals, fill_log_default=True)
    return View(baseline, *select(index, a.estimate(prefix)))


def repeats(messages):
    ids = Counter()
    for _, req, reply in a.tool_coach._arrivals(messages, latest_only=False):
        try:
            page = c._page(req, reply, fill_log_default=True)
        except c._INVALID:
            continue
        if not page:
            continue
        params, _, text, _ = page
        pod = params["pod_name"]
        for line in text.splitlines():
            try:
                row = a.io.parse_object(line.removeprefix(f"{pod}/server: "))
            except (ValueError, RecursionError):
                continue
            key = row.get("http.req.id")
            if (
                row.get("message") == vf._ERROR
                and isinstance(key, str)
                and vf._ID.fullmatch(key)
            ):
                ids[key] += 1
    return ids


def trace(timeline, since):
    first = next((v for v in timeline if v.pending), None)
    ref = first.baseline.visible if first else None
    original = next((v.baseline.visible for v in timeline if v.baseline.early), None)
    combined = min(filter(None, (ref, original)), default=None)
    ids = {k for v in timeline for k in v.pending}
    return {
        "B": original,
        "C": combined,
        "new_evidence": ref,
        "remaining": timeline[-1].baseline.visible - ref if ref else None,
        "first_refs": sorted((r.issued, r.line) for r in first.pending.values())
        if first
        else [],
        "distinct": len(ids),
        "retired": sum(
            len(x.pending.keys() - y.pending.keys()) for x, y in pairwise(timeline)
        ),
        "not_older": len(
            {k for v in timeline for k, r in v.pending.items() if r.end >= since}
        ),
        "last": len(timeline[-1].pending),
    }


def review(archive):
    prior = a.review(
        {
            key: (path, [v.baseline for v in timeline])
            for key, (path, timeline) in archive.items()
        }
    )
    need(
        h.digest(prior)
        == "f769e0a589b4508bcf81e8530a624ba194ad8904b4d0b73ff4671bd2273e9646"
    )
    counts = {p: Counter() for p in prior["counts"]}
    rejects = Counter()
    details = {}
    for key, (path, timeline) in archive.items():
        data = a.io.read_response(path)
        since = a.timestamp_ns(data["before"]["since"])
        need(since is not None)
        info = trace(timeline, since)
        group = "formal" if key.startswith(a.source.BATCHES["v4-learn-S0"]) else "pilot"
        final = timeline[-1]
        appearances = repeats(a.io.evidence_history(data)[:-1])
        need(all(appearances[k] for k in final.pending))
        info.update(
            repeated_lines=sum(appearances.values()) - len(appearances),
            visible_ids=len(appearances),
            repeated_marked=sum(appearances[k] - 1 for k in final.pending),
        )
        details[key] = info
        rejects.update(final.rejects)
        counts[group].update(
            n=1,
            B=int(bool(info["B"])),
            C=int(bool(info["C"])),
            earlier=int(bool(info["B"] and info["C"] < info["B"])),
            new_evidence=int(bool(info["new_evidence"])),
            before_last=int(bool(info["remaining"])),
            **{
                name: info[name]
                for name in (
                    "last",
                    "distinct",
                    "retired",
                    "not_older",
                    "repeated_lines",
                    "repeated_marked",
                    "visible_ids",
                )
            },
        )
    return {"counts": counts, "excluded": rejects, "trace": details}


def run():
    return review(a.collect(observe))


if __name__ == "__main__":
    print(h.encode(run()))
