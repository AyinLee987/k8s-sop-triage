"""Positive counterexamples to clean-log claims, limited to displayed frontend pages.

Counts are per page and may overlap. They do not imply that the request was
in a monitor sample, that it caused latency, or that frontend was at fault.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass

from triage import log_control
from triage.frontend_events import (
    BOUTIQUE_POD_FIELDS,
    ambiguous_ids,
    error_level,
    frontend_source,
)
from triage.frontend_failures import _ROUTES
from triage.holmes_io import parse_object
from triage.log_pages import archived_output, linked_pages, reviewed_events
from triage.log_window import _ns
from triage.request_sample import completion
from triage.trajectory import observation_events

_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}")
_DONE, _ERROR = "request complete", "request error"
_START = "request started"
_CONTAINER_HEADER = re.compile(
    r"^\s*[-*]?\s*(?:container(?:s|\(s\)|[ _-]+name)?|log\s+source)\s*:", re.IGNORECASE
)
_PREFIX = re.compile(r"^\s*[a-z0-9.-]+/[a-z0-9.-]+\s*:", re.IGNORECASE)


def _collect(body, pod, target, identities, facts, conflicts, *, check_start=False, single_stream=False):
    kinds = (_DONE, _ERROR, _START) if check_start else (_DONE, _ERROR)
    page = defaultdict(dict)
    for position, line in enumerate(body.splitlines(), 1):
        line = line.removeprefix(f"{pod}/server: ")
        if not line.lstrip().startswith("{"):
            continue
        try:
            row = parse_object(line)
        except (ValueError, RecursionError):
            conflicts.update(ambiguous_ids(line, kinds))
            continue
        req, kind = row.get("http.req.id"), row.get("message")
        if kind not in kinds or not isinstance(req, str) or not _ID.fullmatch(req):
            continue
        identity = target, row.get("session"), row.get("http.req.method"), row.get("http.req.path")
        previous = facts.setdefault((req, kind), row)
        # Python dictionary equality merges 500 with 500.0 and 1 with True.
        # Those are different records for strict status and duration parsing.
        try:
            same = previous is row or json.dumps(previous, sort_keys=True) == json.dumps(row, sort_keys=True)
        except (ValueError, RecursionError):
            same = False
        if (
            not frontend_source(row, namespace="boutique")
            or any(row.get(k, pod) != pod for k in BOUTIQUE_POD_FIELDS)
            or identities.setdefault(req, identity) != identity
            or not same
        ):
            conflicts.add(req)
            continue
        # Overlapping pages can repeat a line. Within one raw stream even
        # identical repeated markers make the source position ambiguous.
        if single_stream and kind in page[req]:
            conflicts.add(req)
        # Keep start positions for order checks only on the raw stream.
        if single_stream or kind != _START:
            page[req].setdefault(kind, position)
    return page


def _paired(error, done, start):
    stamp = _ns(error.get("timestamp"))
    # A start from any validated page can contradict the pair. Compare
    # application clocks only. Merged logs do not establish start order.
    began = _ns(start.get("timestamp")) if start is not None else None
    return bool(
        error_level(error, required=True)
        and isinstance(error.get("error"), str)
        and error["error"].strip()
        and str(error.get("http.resp.status", done.status)) == str(done.status)
        and stamp is not None
        and (began is None or began <= stamp)
        and 0 <= done.end - stamp < (done.ms + 1) * 1_000_000
    )


@dataclass(frozen=True, repr=False)
class _Observation:
    method: str
    path: str
    status: int
    completion_line: int
    error_line: int | None
    reason: str | None


def _observations(page, facts, conflicts):
    observations = []
    for req, kinds in page.items():
        if req in conflicts or _DONE not in kinds:
            continue
        done = completion(facts[req, _DONE])
        if not done or not _ID.fullmatch(done.session) or _ns(facts[req, _DONE].get("timestamp")) is None:
            continue
        if (done.method, done.path) not in _ROUTES and not (
            done.method == "GET" and re.fullmatch(r"/product/[A-Z0-9]{10}", done.path)
        ):
            continue
        paired = (
            done.status >= 500
            and _ERROR in kinds
            and _paired(facts[req, _ERROR], done, facts.get((req, _START)))
        )
        observations.append(
            _Observation(
                done.method,
                done.path,
                done.status,
                kinds[_DONE],
                kinds[_ERROR] if paired else None,
                facts[req, _ERROR]["error"] if paired else None,
            )
        )
    return observations


def _single_origin(body, params):
    """For RPC attribution require one explicit frontend scope across the entire page."""
    pod, namespace = params.get("pod_name"), params.get("namespace")
    if (
        namespace != "boutique"
        or not log_control._identified(namespace, pod, "frontend")
        or not log_control._source_labels(body, namespace, pod)
    ):
        return False
    prefix = f"{pod}/server: "
    for line in body.splitlines():
        payload = line.removeprefix(prefix)
        if (
            _PREFIX.match(payload)
            or _CONTAINER_HEADER.match(payload)
            or log_control._DECLARATION.match(payload)
        ):
            return False
    return True


def current_page(body, params):
    """Pair one validated reply in isolation. No other page may supply or veto a match."""
    facts, conflicts = {}, set()
    if not _single_origin(body, params):
        return []
    pod = params["pod_name"]
    page = _collect(body, pod, pod, {}, facts, conflicts, check_start=True)
    return _observations(page, facts, conflicts)


def _members(page, facts, identities, burst):
    # Verify every selected completion at the original source. Never fill a gap
    # from another page, even if it repeats the exact same request.
    selected = {}
    for req, stamp in burst.members.items():
        if (
            _DONE not in page.get(req, {})
            or identities[req][0] != burst.target
            or _ns(facts[req, _DONE].get("timestamp")) != stamp
        ):
            return {}
        selected[req] = page[req]
    return selected


def _observed_pages(record, trace, *, require_archive=False, burst=None):
    """Keep request identity and raw errors local. Only cite facts visible together on a page."""
    if not isinstance(trace, dict) or trace.get("state") not in ("review", "no_flags"):
        return
    args, reported = {}, trace.get("events")
    problems = {}
    events = (
        reviewed_events(record, trace, args, conflicts=problems)
        if require_archive
        else observation_events(record, log_args=args)
    )
    if not events or not isinstance(reported, list) or len(events) != len(reported):
        return
    identities, facts, conflicts, pages = {}, {}, set(), []
    for event, body, footer, counts, in_scope in linked_pages(record, events, args, ("frontend",)):
        call = event["call"]
        if event != reported[call - 1]:
            return
        _, shown, _, omitted = counts
        page = _collect(
            body, args[call]["pod_name"], event["target"], identities, facts, conflicts, check_start=True
        )
        # A bad source row on this reply must not hide a conflicting
        # completion on a different row. Never cite the disqualified page.
        if not in_scope:
            continue
        # Even a visible contradiction on a page without an intact archive
        # can veto a request identity. Never use that archive to fill a gap.
        if require_archive and (
            call in problems
            or not _single_origin(body, args[call])
            or not archived_output(record["tool_calls"][call - 1], body, footer, args[call])
        ):
            continue
        pages.append((event["visible_from"], call, (shown, omitted), page))

    for visible, call, (shown, omitted), page in sorted(pages):
        if burst is not None:
            if (call, visible) != (burst.fact["call"], burst.fact["visible_from"]):
                continue
            page = _members(page, facts, identities, burst)
        observations = _observations(page, facts, conflicts)
        if burst is not None and len(observations) != len(burst.members):
            continue
        if observations:
            yield visible, call, shown, omitted, observations


def page_facts(record, trace) -> list[dict]:
    """Count usable business completions, keeping pages with zero observed failures."""
    output = []
    for visible, call, shown, omitted, observations in _observed_pages(record, trace):
        exact = other = paired = 0
        witnesses = {}
        for fact in observations:
            if fact.status < 500:
                continue
            exact += fact.status == 500
            other += fact.status != 500
            proof = {"completion_line": fact.completion_line}
            witnesses.setdefault("http_5xx", proof)
            if fact.status == 500:
                witnesses.setdefault("http_500", proof)
            if fact.error_line is not None:
                paired += 1
                witnesses.setdefault("paired_errors", {**proof, "error_line": fact.error_line})
        output.append(
            {
                "usable": len(observations),
                "witnesses": witnesses,
                "call": call,
                "visible_from": visible,
                "shown": shown,
                "omitted": omitted,
                "http_500": exact,
                "other_5xx": other,
                "paired_errors": paired,
            }
        )
    return output


def inspect(record, trace) -> list[dict]:
    """Return only positive per-call counts. Never combine an error and completion across pages."""
    return [
        {k: v for k, v in row.items() if k not in ("usable", "witnesses")}
        for row in page_facts(record, trace)
        if row["http_500"] or row["other_5xx"]
    ]


def counterexample(page, measure):
    """A single witness to a zero claim. The count also includes other matching requests on that page."""
    if measure not in page["witnesses"]:
        return None
    count = page["http_500"] + page["other_5xx"] if measure == "http_5xx" else page[measure]
    return {
        "call": page["call"],
        "visible_from": page["visible_from"],
        "count": count,
        **page["witnesses"][measure],
    }


def location(fact):
    done = f"第 {fact['completion_line']} 行完成记录"
    if "error_line" in fact:
        return f"第 {fact['error_line']} 行错误记录与" + done
    return done
