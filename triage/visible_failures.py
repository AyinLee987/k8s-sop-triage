"""Positive counterexamples to clean-log claims, limited to displayed frontend pages.

Counts are per page and may overlap. They do not imply that the request was
in a monitor sample, that it caused latency, or that frontend was at fault.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict

from triage.frontend_failures import _ROUTES
from triage.holmes_io import parse_object
from triage.log_pages import validated_pages
from triage.log_window import _ns
from triage.request_sample import completion
from triage.trajectory import observation_events

_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}")
_DONE, _ERROR = "request complete", "request error"


def _ambiguous(line):
    """Duplicate keys must not silently remove a contradiction to another occurrence of the same ID."""
    try:
        pairs = json.loads(line, object_pairs_hook=tuple)
    except (ValueError, RecursionError):
        return ()
    if not isinstance(pairs, tuple) or not any(k == "message" and v in (_DONE, _ERROR) for k, v in pairs):
        return ()
    return [v for k, v in pairs if k == "http.req.id" and isinstance(v, str)]


def _collect(body, pod, target, identities, facts, conflicts):
    page = defaultdict(dict)
    for position, line in enumerate(body.splitlines(), 1):
        line = line.removeprefix(f"{pod}/server: ")
        if not line.lstrip().startswith("{"):
            continue
        try:
            row = parse_object(line)
        except (ValueError, RecursionError):
            conflicts.update(_ambiguous(line))
            continue
        req, kind = row.get("http.req.id"), row.get("message")
        if kind not in (_DONE, _ERROR) or not isinstance(req, str) or not _ID.fullmatch(req):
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
            any(row.get(k, "server") != "server" for k in ("container", "container_name"))
            or identities.setdefault(req, identity) != identity
            or not same
        ):
            conflicts.add(req)
            continue
        page[req].setdefault(kind, position)
    return page


def _paired(error, done):
    levels = [error[k] for k in ("severity", "level") if k in error]
    stamp = _ns(error.get("timestamp"))
    return bool(
        levels
        and all(isinstance(v, str) and v.lower() == "error" for v in levels)
        and isinstance(error.get("error"), str)
        and error["error"].strip()
        and str(error.get("http.resp.status", done.status)) == str(done.status)
        and stamp is not None
        and 0 <= done.end - stamp < (done.ms + 1) * 1_000_000
    )


def page_facts(record, trace) -> list[dict]:
    """Count usable business completions, keeping pages with zero observed failures."""
    if not isinstance(trace, dict) or trace.get("state") not in ("review", "no_flags"):
        return []
    args, reported = {}, trace.get("events")
    events = observation_events(record, log_args=args)
    if not events or not isinstance(reported, list) or len(events) != len(reported):
        return []
    identities, facts, conflicts, pages = {}, {}, set(), []
    for event, body, _, counts in validated_pages(record, events, args, ("frontend",)):
        call = event["call"]
        if event != reported[call - 1]:
            return []
        _, shown, _, omitted = counts
        page = _collect(body, args[call]["pod_name"], event["target"], identities, facts, conflicts)
        pages.append((event["visible_from"], call, (shown, omitted), page))

    output = []
    for visible, call, (shown, omitted), page in sorted(pages):
        exact = other = paired = usable = 0
        witnesses = {}
        for req, kinds in page.items():
            if req in conflicts or _DONE not in kinds:
                continue
            done = completion(facts[req, _DONE])
            if (
                not done
                or not _ID.fullmatch(done.session)
                or _ns(facts[req, _DONE].get("timestamp")) is None
            ):
                continue
            if (done.method, done.path) not in _ROUTES and not (
                done.method == "GET" and re.fullmatch(r"/product/[A-Z0-9]{10}", done.path)
            ):
                continue
            usable += 1
            if done.status < 500:
                continue
            exact += done.status == 500
            other += done.status != 500
            proof = {"completion_line": kinds[_DONE]}
            witnesses.setdefault("http_5xx", proof)
            if done.status == 500:
                witnesses.setdefault("http_500", proof)
            if _ERROR in kinds and _paired(facts[req, _ERROR], done):
                paired += 1
                witnesses.setdefault("paired_errors", {**proof, "error_line": kinds[_ERROR]})
        if usable:
            output.append(
                {
                    "usable": usable,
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
