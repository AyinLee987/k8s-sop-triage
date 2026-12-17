"""Local source coordinates of frontend requests. Never infer a pair from an excerpt."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass

from triage import (
    holmes_io,
    log_pages,
    request_sample,
    retained_logs,
    trajectory,
    visible_failures,
)


@dataclass(frozen=True, repr=False, slots=True)
class Request:
    """Positions from a single confirmed page. Number is local to the investigation."""

    page: int
    number: int
    done: tuple[int, ...]
    error: tuple[int, ...]
    ms: float
    status: int
    checkout: bool


def _positions(body, pod):
    """All copies of the same row can witness it. Conflicting copies are vetoed separately."""
    positions = defaultdict(list)
    for i, line in enumerate(body.splitlines()):
        try:
            item = holmes_io.parse_object(line.removeprefix(f"{pod}/server: "))
        except (ValueError, RecursionError):
            continue
        req, kind = item.get("http.req.id"), item.get("message")
        if isinstance(req, str) and kind in ("request error", "request complete"):
            positions[req, kind].append(i)
    return positions


def _join(raw, rows, bodies):
    calls = {row["call"]: p for p, row in enumerate(rows) if row["service"] == "frontend"}
    if not calls:
        return ()
    args, problems = {}, {}
    events = log_pages.reviewed_events(
        raw, trajectory.review(raw), args, conflicts=problems, allow_abstain=True
    )
    if not events:
        return ()
    identities, facts, conflicts = {}, {}, set()
    pages = []
    checked = set()
    for event, body, footer, tool, params, reply in log_pages._page_inputs(raw, events, args, ("frontend",)):
        if not log_pages._counts(params, body, footer) or not log_pages._matches(
            tool, params, reply, body, footer
        ):
            continue
        call = event["call"]
        pod = args[call]["pod_name"]
        p = calls.get(call)
        if p is not None:
            # The visible-message parser trims initial horizontal space. Preserve
            # the retained coordinates and allow that only for a JSON first row.
            exact = body.replace("\r\n", "\n")
            original = bodies[p]
            if exact == original or (exact.startswith("{") and original.lstrip(" \t") == exact):
                body = original
                checked.add(p)
        # Even a page excluded from the excerpt can veto the identity.
        page = visible_failures._collect(
            body, pod, event["target"], identities, facts, conflicts, check_start=True
        )
        if (
            p in checked
            and call not in problems
            and log_pages._frontend_scope(body, params)
            and visible_failures._single_origin(body, args[call])
            and event["visible_from"] == rows[p]["visible_from"]
        ):
            pages.append((p, page, pod))
    # A single out-of-scope row can disqualify a page for positive evidence.
    # It must not hide a contradictory completion elsewhere in that same body.
    for call, p in calls.items():
        if p not in checked:
            pod = raw["tool_calls"][call - 1]["result"]["params"]["pod_name"]
            visible_failures._collect(
                bodies[p], pod, rows[p]["target"], identities, facts, conflicts, check_start=True
            )
    numbers = {}
    requests = []
    for p, page, pod in sorted(pages):
        positions = _positions(bodies[p], pod)
        by_done = {items["request complete"]: req for req, items in page.items() if "request complete" in items}
        for observed in visible_failures._observations(page, facts, conflicts):
            key = by_done[observed.completion_line]
            done = request_sample.completion(facts[key, "request complete"])
            completed = tuple(positions[key, "request complete"])
            error = () if observed.error_line is None else tuple(positions[key, "request error"])
            if (
                not done
                or observed.completion_line - 1 not in completed
                or (observed.error_line is not None and observed.error_line - 1 not in error)
            ):
                raise ValueError("unbound retained request")
            requests.append(
                Request(
                    p,
                    numbers.setdefault(key, len(numbers)),
                    completed,
                    error,
                    done.ms,
                    done.status,
                    (done.method, done.path) == ("POST", "/cart/checkout"),
                )
            )
    return tuple(requests)


def inspect(raw, counts=None):
    """Acquire and verify every source again. Never accept caller-provided row positions."""
    pages = tuple(retained_logs.pages(raw, Counter() if counts is None else counts))
    rows = tuple(row for row, _ in pages)
    bodies = tuple(body for _, body in pages)
    return rows, bodies, _join(raw, rows, bodies)
