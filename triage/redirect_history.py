"""Visible frontend sequences only. Access logs do not establish a redirect target."""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass, field
from operator import itemgetter

from triage.frontend_events import app_source, error_level
from triage.holmes_io import parse_object
from triage.log_pages import (
    archived_output,
    reviewed_events,
    validated_pages,
    visible_times,
)
from triage.log_time import timestamp_ns
from triage.request_sample import completion

_MS = 1_000_000
_LIMIT = 5 * _MS
_START, _END, _ERROR = "request started", "request complete", "request error"
_POST, _GET = ("POST", "/cart"), ("GET", "/cart")


@dataclass(frozen=True, repr=False)
class _Entry:
    key: str
    session: str
    pod: str
    route: tuple[str, str]
    kind: str
    at: int
    code: int | None
    ms: int | None
    contrary: bool
    line: int = field(compare=False)


def _contrary_location(data, headers=False):
    """Only inspect named fields. A header can veto a request but never prove one."""
    if isinstance(data, dict):
        if headers and str(data.get("name", "")).lower() == "location":
            return data.get("value") not in ("/cart", ["/cart"])
        for key, value in data.items():
            field_name = key.lower().rsplit(".", 1)[-1]
            if field_name == "location" and value not in ("/cart", ["/cart"]):
                return True
            if field_name in ("http", "response", "resp", "headers", "header") and _contrary_location(
                value, field_name in ("headers", "header")
            ):
                return True
    if headers and isinstance(data, list):
        if len(data) == 2 and isinstance(data[0], str) and data[0].lower() == "location":
            return data[1] != "/cart"
        return any(_contrary_location(item, True) for item in data)
    if headers and isinstance(data, str):
        for line in data.splitlines():
            name, sep, value = line.partition(":")
            if sep and name.strip().lower() == "location" and value.strip() != "/cart":
                return True
    return False


def _entries(body, footer, params, invalid):
    pod = params["pod_name"]
    entries = []
    for line, text in enumerate(body.splitlines(), 1):
        text = text.removeprefix(f"{pod}/server: ")
        if not text.lstrip().startswith("{"):
            if "http.req." in text:
                raise ValueError("untrusted request prefix")
            continue
        row = parse_object(text)
        kind = row.get("message")
        if "http.req.id" not in row and kind not in (_START, _END, _ERROR):
            continue
        key, user = row.get("http.req.id"), row.get("session")
        route = row.get("http.req.method"), row.get("http.req.path")
        stamp = timestamp_ns(row.get("timestamp"))
        if stamp is None or any(
            not isinstance(v, str) or not v or v != v.strip() for v in (key, user, kind, *route)
        ):
            raise ValueError("incomplete request identity or clock")
        if (
            "time" in row
            or not app_source(row)
            or row.get("namespace", params["namespace"]) != params["namespace"]
            or any(row.get(k, pod) != pod for k in ("pod", "pod_name", "hostname"))
        ):
            invalid.add(key)
        code, ms = row.get("http.resp.status"), row.get("http.resp.took_ms")
        if kind in (_START, _END) and any(row.get(k, "debug") != "debug" for k in ("level", "severity")):
            invalid.add(key)
        if kind == _END:
            if type(code) is not int or type(ms) is not int or completion(row) is None:
                invalid.add(key)
        elif kind == _ERROR:
            if not error_level(row) or (code is not None and type(code) is not int):
                invalid.add(key)
        elif kind == _START and ("http.resp.status" in row or "http.resp.took_ms" in row):
            invalid.add(key)
        entries.append(
            _Entry(
                key,
                user,
                pod,
                route,
                kind,
                stamp,
                code if type(code) is int else None,
                ms if type(ms) is int else None,
                _contrary_location(row),
                line,
            )
        )
    stamps = {e.at for e in entries}
    return entries if visible_times(params, footer, stamps) == stamps else []


def _valid(entries):
    """One identity and one pair of boundary observations across all copies."""
    if len({(e.pod, e.session, e.route) for e in entries}) != 1:
        return False
    starts, ends, errors = ({e for e in entries if e.kind == kind} for kind in (_START, _END, _ERROR))
    if len(starts) != 1 or len(ends) != 1 or len(errors) > 1:
        return False
    first, last = starts.pop(), ends.pop()
    return (
        all(first.at <= e.at <= last.at for e in entries)
        and (last.at - first.at) // _MS == last.ms
        and all(last.code >= 400 and e.code in (None, last.code) for e in errors)
    )


def _start_bounds(end):
    """Closed nanosecond bounds for a truncated whole-millisecond duration."""
    if end.ms is None or not 0 <= end.ms < 2**63:
        return None
    hi = end.at - end.ms * _MS
    return hi - _MS + 1, hi


def _activity(groups):
    """Partial requests can veto an overlap. They can never fill missing lines."""
    activity = defaultdict(list)
    for entries in groups.values():
        lo, hi = min(e.at for e in entries), max(e.at for e in entries)
        started = any(e.kind == _START for e in entries)
        if not started:
            for e in entries:
                if e.kind == _END:
                    # Integer milliseconds are truncated. Treat the entire
                    # possible duration as a veto, never as a positive match.
                    bounds = _start_bounds(e)
                    lo = min(lo, bounds[0] if bounds else float("-inf"))
        if started and not any(e.kind == _END for e in entries):
            hi = float("inf")
        for session in {e.session for e in entries}:
            activity[session].append((lo, hi))
    return {
        user: (sorted(lo for lo, _ in intervals), sorted(hi for _, hi in intervals))
        for user, intervals in activity.items()
    }


def _other_target(groups, invalid):
    """Cross-page veto only. A possible different first hop precludes a general edit."""
    posts, carts = defaultdict(list), defaultdict(list)
    alternatives = []
    for key, entries in groups.items():
        routes = {e.route for e in entries}
        ends = [e for e in entries if e.kind == _END]
        if _POST in routes and any(e.code == 302 for e in ends):
            if len(routes) != 1 or len(ends) != 1 or any(e.contrary for e in entries):
                return True
            end = ends[0]
            posts[end.pod, end.session].append((end.at, key))
        starts = [e for e in entries if e.kind == _START]
        if routes == {_GET}:
            if key not in invalid:
                start = starts[0]
                carts[start.pod, start.session].append(start.at)
            continue
        observed = {(e.pod, e.session) for e in starts}
        for e in starts:
            alternatives.append(((e.pod, e.session), key, e.at, e.at))
        for e in ends:
            scope = e.pod, e.session
            if (scope not in observed or key in invalid) and (bounds := _start_bounds(e)):
                alternatives.append((scope, key, *bounds))

    for times in (*posts.values(), *carts.values()):
        times.sort()
    for scope, key, lo, hi in alternatives:
        if not (redirects := posts.get(scope)):
            continue
        # Only the latest eligible 302 needs checking. Any earlier one is
        # farther away and has at least the same intervening observations.
        i = bisect_right(redirects, hi, key=itemgetter(0)) - 1
        if i >= 0 and redirects[i][1] == key:
            i -= 1
        if i < 0 or lo - redirects[i][0] > _LIMIT:
            continue
        # A subsequent action after a known earlier cart view is not a
        # competing first hop. A tie with that view remains ambiguous.
        views = carts.get(scope, ())
        j = bisect_left(views, lo)
        if j == 0 or views[j - 1] < redirects[i][0]:
            return True
    return False


def _match(rows, invalid, activity):
    product, viewed, post, added, cart, done = rows
    keys = {product.key, post.key, cart.key}
    starts, ends = activity
    if (
        len(keys) != 3
        or not keys.isdisjoint(invalid)
        or any(
            a.kind != _START or b.kind != _END or a.key != b.key
            for a, b in ((product, viewed), (post, added), (cart, done))
        )
        or product.route[0] != "GET"
        or not re.fullmatch(r"/product/[A-Z0-9]{10}", product.route[1])
        or viewed.code != 200
        or post.route != _POST
        or added.code != 302
        or cart.route != _GET
        or done.code not in (200, 500)
        or not 0 <= post.at - viewed.at <= _LIMIT
        or not 0 <= cart.at - added.at <= _LIMIT
        # Exactly these three distinct requests intersect this session window.
        or bisect_right(starts, done.at) - bisect_left(ends, product.at) != 3
    ):
        return None
    return {
        "product": [product.line, viewed.line],
        "post": [post.line, added.line],
        "cart": [cart.line, done.line],
        "status": done.code,
        "product_gap_ns": post.at - viewed.at,
        "cart_gap_ns": cart.at - added.at,
    }


def sequences(raw, trace):
    """One earliest compact sequence per visible session, never joined across pages.

    No claims about omitted rows, Location headers or the client's behavior.
    Each line pair is the start and completion on the cited page.
    """
    if not isinstance(raw, dict) or not isinstance(trace, dict):
        return []
    params = {}
    if not (events := reviewed_events(raw, trace, params)):
        return []
    invalid, groups, pages = set(), defaultdict(set), []
    for event, body, footer, _ in validated_pages(raw, events, params, {"frontend"}):
        call = event["call"]
        args = params[call]
        result = raw["tool_calls"][call - 1]["result"]
        if not archived_output(result, body, footer, args):
            return []
        sessions = defaultdict(list)
        try:
            entries = _entries(body, footer, args, invalid)
        except (ValueError, RecursionError):
            return []
        for e in dict.fromkeys(entries):
            groups[e.key].add(e)
            if e.kind in (_START, _END):
                sessions[e.session].append(e)
        for user, rows in sessions.items():
            if len(rows) >= 6:
                pages.append((event["visible_from"], call, user, rows))
    invalid.update(k for k, group in groups.items() if k not in invalid and not _valid(group))
    if _other_target(groups, invalid):
        return []
    activity = _activity(groups)
    best = {}
    for visible, call, user, rows in pages:
        for index in range(len(rows) - 5):
            first = rows[index]
            rank = first.at, visible, call, first.line
            if user in best and best[user][0] <= rank:
                continue
            if match := _match(rows[index : index + 6], invalid, activity[user]):
                best[user] = (rank, {"call": call, "visible_from": visible, **match})
    return sorted((m for _, m in best.values()), key=lambda m: (m["visible_from"], m["call"], m["product"]))
