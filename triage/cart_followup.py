"""Same-session frontend activity after a failed cart view, scoped to visible pages."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field

from triage.frontend_events import ambiguous_ids, app_source, error_level
from triage.holmes_io import parse_object
from triage.log_pages import reviewed_events, validated_pages, visible_times
from triage.log_time import NS, timestamp_ns
from triage.request_sample import completion

_MS = 1_000_000
_UNCERTAIN = object()
_CART = ("GET", "/cart")
_ORDER = ("POST", "/cart/checkout")
_MARKERS = {
    "request started": "started",
    "placing order": "placing",
    "order placed": "placed",
    "request error": "error",
    "request complete": "complete",
}


@dataclass(frozen=True, repr=False)
class _Line:
    time: int
    status: int | None
    elapsed: int | None
    ref: dict = field(compare=False)


def _read(event, body, args, footer, invalid):
    pod = args["pod_name"]
    rows = []
    for index, line in enumerate(body.splitlines(), 1):
        text = line.removeprefix(f"{pod}/server: ")
        if not text.lstrip().startswith("{"):
            continue
        try:
            row = parse_object(text)
        except (ValueError, RecursionError):
            invalid.update(ambiguous_ids(text, _MARKERS))
            continue
        key = row.get("http.req.id")
        msg = row.get("message")
        if not isinstance(key, str) or not key or key.strip() != key or not isinstance(msg, str):
            continue
        if msg not in _MARKERS:
            continue
        t = timestamp_ns(row.get("timestamp"))
        if (
            t is None
            or "time" in row
            or not app_source(row)
            or row.get("namespace", "boutique") != "boutique"
            or any(row.get(name, pod) != pod for name in ("pod", "pod_name", "hostname"))
        ):
            invalid.add(key)
            continue
        rows.append((t, index, key, _MARKERS[msg], row))
    allowed = visible_times(args, footer, [r[0] for r in rows])
    for t, index, key, marker, row in rows:
        if t not in allowed:
            continue
        route = row.get("http.req.method"), row.get("http.req.path")
        status = row.get("http.resp.status")
        elapsed = None
        if route not in (_CART, _ORDER) or (marker in ("placing", "placed") and route != _ORDER):
            invalid.add(key)
            continue
        if marker == "complete":
            # The frontend reports an integer duration rounded down. Use the
            # shared traffic exclusions and require this exact representation.
            if (
                completion(row) is None
                or type(status) is not int
                or type(elapsed := row.get("http.resp.took_ms")) is not int
            ):
                invalid.add(key)
                continue
        elif (marker == "error" and not error_level(row)) or (
            status is not None and (marker != "error" or type(status) is not int)
        ):
            invalid.add(key)
            continue
        ref = {
            "call": event["call"],
            "line": index,
            "visible_from": event["visible_from"],
        }
        yield (
            key,
            (pod, row.get("session"), route),
            marker,
            _Line(t, status, elapsed, ref),
        )


def _consistent(group):
    # The start log is written after the timer begins and the completion
    # after it stops. A boundary crossing can therefore exclude a real pair.
    # Never move a logged event to make its displayed duration fit.
    if "complete" not in group:
        return False
    last = group["complete"]
    if "error" in group and (
        "placed" in group or last.status < 400 or group["error"].status not in (None, last.status)
    ):
        return False
    if "placed" in group and not 200 <= last.status < 300:
        return False
    times = [group[m].time for m in _MARKERS.values() if m in group]
    if times != sorted(times):
        return False
    if "started" in group:
        return (last.time - times[0]) // _MS == last.elapsed
    return times[0] > last.time - (last.elapsed + 1) * _MS


def _requests(record, events, params, *, cart_pages=None):
    invalid, context, groups = set(), {}, defaultdict(dict)
    possible = []
    copies = Counter()
    pages = validated_pages(record, events, params, {"frontend"})
    for event, body, footer, _ in pages:
        for key, identity, marker, row in _read(event, body, params[event["call"]], footer, invalid):
            if (identity[2] == _ORDER and marker in ("started", "placing", "complete")) or (
                identity[2] == _CART and marker == "complete" and row.status >= 400
            ):
                possible.append((key, identity, marker, row))
                if cart_pages is not None and identity[2] == _CART:
                    # Retain each page's first copy for callers requiring one
                    # common source. Validate identities globally below.
                    which = (row.ref["visible_from"], row.ref["call"])
                    cart_pages.setdefault(which, {}).setdefault(key, row)
            if context.setdefault(key, identity) != identity:
                invalid.add(key)
                continue
            old = groups[key].get(marker)
            if old:
                if row != old:
                    invalid.add(key)
                    continue
                if marker == "complete":
                    copies[key] += 1
                if (row.ref["visible_from"], row.ref["call"]) >= (
                    old.ref["visible_from"],
                    old.ref["call"],
                ):
                    continue
            groups[key][marker] = row
    carts, orders = {}, {}
    for key, group in groups.items():
        if key in invalid or not _consistent(group):
            continue
        pod, session, route = context[key]
        if route == _CART and group["complete"].status >= 400:
            carts[key] = pod, session, group["complete"]
        elif route == _ORDER:
            orders[key] = pod, session, group
    # A request excluded for conflicting observations or a missing completion
    # can still compete for a pairing. Keep each usable part only as a veto.
    competing = [r for r in possible if r[0] not in carts and r[0] not in orders]
    return carts, orders, copies, competing


def _candidate(cart, group):
    """Check the actual start, or the whole possible interval (lo, hi].

    A placing marker is direct evidence of submission. It also caps the
    possible start time. Completion-only estimates assume negligible logging
    delay and an elapsed time truncated to integer milliseconds.
    """
    if "complete" not in group:
        marker = group.get("started") or group["placing"]
        return _UNCERTAIN if 0 < marker.time - cart.time <= NS else None
    last = group["complete"]
    if "started" in group:
        lo = hi = group["started"].time - cart.time
        if not 0 < lo <= NS:
            return None
        basis = "started"
    else:
        hi = last.time - cart.time - last.elapsed * _MS
        lo = hi - _MS
        basis = "placing" if "placing" in group else "inferred"
        if hi <= 0 or lo >= NS:
            return None
        if "placing" in group:
            submitted = group["placing"].time - cart.time
            if submitted <= 0:
                return None
            hi = min(hi, submitted)
            if submitted > NS:
                return _UNCERTAIN
        # A possible second match at a boundary also blocks a unique match.
        if lo < 0 or hi > NS:
            return _UNCERTAIN
    return basis, lo, hi


def _vetoes(carts, orders, competing):
    vetoes = set()
    for key, (pod, session, route), marker, row in competing:
        if route == _CART:
            for oid, (other, user, group) in orders.items():
                if other == pod and user == session and _candidate(row, group) is not None:
                    vetoes.add((key, oid))
        else:
            for cid, (other, user, cart) in carts.items():
                if other == pod and user == session and _candidate(cart, {marker: row}) is not None:
                    vetoes.add((cid, key))
    return vetoes


def _pair(cart, group, result):
    basis, lo, hi = result
    complete = group["complete"]
    pair = {
        "cart": cart.ref,
        "checkout": complete.ref,
        "cart_status": cart.status,
        "status": complete.status,
        "basis": basis,
        "visible_from": max(cart.ref["visible_from"], *(x.ref["visible_from"] for x in group.values())),
        "gap_ns": group[basis].time - cart.time if basis != "inferred" else None,
        "start_bounds_ns": [lo, hi],
        "complete_gap_ns": complete.time - cart.time,
    }
    for marker in ("started", "placing", "placed"):
        if marker in group:
            pair[marker] = group[marker].ref
            pair[marker + "_gap_ns"] = group[marker].time - cart.time
    return pair


def inspect(record, trace):
    """Compare distinct completed requests on trusted visible pages only.

    Uniqueness is local. An omitted or conflicting request can be missing
    from the candidate set. A follow-up says nothing about user intent.
    """
    params = {}
    if not (events := reviewed_events(record, trace, params)):
        return None
    carts, orders, copies, competing = _requests(record, events, params)
    work = len(carts) * len(orders) + len(competing) * max(len(carts), len(orders))
    if not carts or work > 500_000:
        return None
    # Require uniqueness in both directions, including uncertain edges.
    vetoes = _vetoes(carts, orders, competing)
    degree = Counter(key for edge in vetoes for key in edge)
    candidates = []
    different = 0
    for cid, (pod, session, cart) in carts.items():
        for oid, (other_pod, other_session, group) in orders.items():
            if other_pod != pod:
                continue
            result = _candidate(cart, group)
            if result is None:
                continue
            if session != other_session:
                different += result is not _UNCERTAIN
                continue
            degree.update((cid, oid))
            candidates.append((cid, oid, result))
    pairs = [
        _pair(carts[cid][2], orders[oid][2], result)
        for cid, oid, result in candidates
        if result is not _UNCERTAIN and degree[cid] == degree[oid] == 1
    ]
    direct = sum(p["basis"] != "inferred" for p in pairs)
    return {
        "report_turn": trace["turns"],
        "window_ms": NS // _MS,
        "cart_failures": len(carts),
        "cart_sessions": len({session for _, session, _ in carts.values()}),
        "duplicate_cart_lines": sum(copies[k] for k in carts),
        "different_session_pairs": different,
        "ambiguous_pairs": len(vetoes) + len(candidates) - len(pairs),
        "direct": direct,
        "inferred": len(pairs) - direct,
        "pairs": pairs,
    }
