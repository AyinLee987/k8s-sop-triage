"""Relative checkout timings from visible Holmes log pages, never an RPC attribution."""

from __future__ import annotations

import datetime as dt
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from hashlib import sha256
from itertools import pairwise
from statistics import median

from triage import tool_evidence
from triage.card_refusal import within_request
from triage.holmes_io import evidence_history, parse_object
from triage.log_preview import split_output
from triage.trajectory import _arguments, _log_body, observation_events

_MS = 1_000_000
_FRONT = ("placing order", "order placed", "request complete")
_CHECKOUT = ("[PlaceOrder] user_id=", "payment went through (", "order confirmation email sent to ")
_SHIPPING = tuple(f"[{rpc}] {step} request" for rpc in ("GetQuote", "ShipOrder") for step in ("received", "completed"))
_PAYMENT = ("PaymentService#Charge invoked with request ", "Transaction processed: ")
_MARKERS = {"frontend": _FRONT, "checkoutservice": _CHECKOUT, "shippingservice": _SHIPPING,
            "paymentservice": _PAYMENT}


@dataclass(frozen=True, repr=False)
class _Event:
    time: int
    target: int  # local Pod number, not exported
    marker: str
    request: str
    session: str
    elapsed: int
    row_digest: bytes  # Ephemeral equality key, never part of a report.


def _time(row):
    stamp = row.get("timestamp")
    if stamp is None and type(row.get("time")) is int and 10**12 <= row["time"] < 10**13:
        return row["time"] * _MS
    match = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?Z", str(stamp))
    if not match:
        raise ValueError("invalid timestamp")
    second = dt.datetime.fromisoformat(match[1] + "+00:00")
    return int(second.timestamp()) * 10**9 + int((match[2] or "").ljust(9, "0"))


def _event(row, service, target):
    msg = row.get("message")
    if not isinstance(msg, str):
        return
    markers = _MARKERS[service]
    if service in ("frontend", "shippingservice"):
        marker = msg if msg in markers else None
    else:
        marker = next((s for s in markers if msg.startswith(s)), None)
    if not marker and not re.search(r"\bretr(?:y|ies|ied|ying)\b", msg, re.IGNORECASE):
        return
    request = session = ""
    elapsed = -1
    if service == "frontend":
        if row.get("http.req.path") != "/cart/checkout" or row.get("http.req.method") != "POST":
            return
        request, session = row.get("http.req.id"), row.get("session")
        if not all(isinstance(v, str) and v.strip() for v in (request, session)):
            raise ValueError("missing request identity")
        if marker == _FRONT[-1]:
            value = row.get("http.resp.took_ms")
            status = row.get("http.resp.status")
            if type(status) is int and status == 200 and type(value) is int and 0 <= value <= 60000:
                elapsed = value
    elif marker == _CHECKOUT[0]:
        match = re.match(r'\[PlaceOrder\] user_id="([^"]+)"', msg)
        session = match[1] if match else ""
    # A common marker prefix and a coarse timestamp cannot identify a reread.
    # Canonical JSON preserves structured type distinctions such as true vs 1.
    encoded = json.dumps(row, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()
    return _Event(_time(row), target, marker or "retry", request, session, elapsed, sha256(encoded).digest())


def _observations(record, events):
    messages = evidence_history(record)
    responses = {m["tool_call_id"]: m for m in messages if m["role"] == "tool"}
    params = {c["id"]: _arguments(c) for m in messages if m["role"] == "assistant"
              for c in m.get("tool_calls") or []}
    pages = defaultdict(lambda: defaultdict(dict))
    filtered, discarded, damaged = set(), [], set()
    for event, call in zip(events, record["tool_calls"]):
        svc, number = event.get("service"), event["call"]
        if svc not in _MARKERS or not event.get("boutique") or event["status"] != "success":
            continue
        token = call["tool_call_id"]
        args = params[token]
        pod = args.get("pod_name")
        if (not isinstance(pod, str) or not re.fullmatch(rf"{svc}(?:-[a-z0-9-]+)?", pod)
                or any(args.get(k) for k in ("previous", "previous_logs", "all_containers"))
                or any(args.get(k) not in ("", None, "server") for k in ("container", "container_name"))):
            continue
        if event["filtered"]:
            filtered.add(number)
        reply = responses[token]
        visible = _log_body(reply["content"])
        seen = Counter()
        try:
            # As for a partial page, a conflicting reply can conceal a competing request.
            if tool_evidence.problem(call, args, reply, visible):
                raise ValueError("conflicting tool reply")
            body, _ = split_output(visible)
            for position, line in enumerate(body.splitlines()):
                line = line.removeprefix(pod + "/server: ").strip()
                if not line.startswith("{"):
                    if line.startswith(pod + "/log-shipper: "):
                        continue
                    if any(m in line for m in _MARKERS[svc]) or re.search(r"truncated|omitted", line, re.IGNORECASE):
                        raise ValueError("partial page")
                    continue
                row = parse_object(line)
                if any(row.get(k) not in (None, "", "server") for k in ("container", "container_name")):
                    continue
                item = _event(row, svc, event["target"])
                if item:
                    # Preserve the maximum visible multiplicity across pages and the
                    # order on each page, including pages only usable as counterevidence.
                    pages[svc][item, seen[item]][number] = position
                    seen[item] += 1
        except (ValueError, RecursionError, OverflowError):
            discarded.append(number)
            damaged.add(svc)
    for svc in damaged:
        pages.pop(svc, None)  # Other reads may mask a retry in a malformed page.
    return pages, filtered, discarded


def _one(items, pages, markers, filtered, unfiltered_only):
    """One complete sequence on a single page from a single Pod, with no competing events."""
    if len(items) != len(markers):
        return
    by_marker = {item[0].marker: item for item in items}
    if by_marker.keys() != set(markers) or len({key[0].target for key in items}) != 1:
        return
    ordered = [by_marker[marker] for marker in markers]
    for a, b in pairwise(ordered):
        if a[0].time > b[0].time:
            return
        if a[0].time == b[0].time:
            # Only a page showing both tied markers can establish their order.
            # A reverse occurrence anywhere vetoes the match, even on a filtered page.
            shared = pages[a].keys() & pages[b].keys()
            if any(pages[a][n] >= pages[b][n] for n in shared):
                return
    common = set.intersection(*(set(pages[key]) for key in items))
    if unfiltered_only:
        common.difference_update(filtered)
    if common:
        return min(common, key=lambda n: (n in filtered, n)), [key[0] for key in ordered]


def _ms(start, end):
    return round((end.time - start.time) / _MS, 3)


def _candidates(pages, filtered, first, last, row, unfiltered_only):
    def inside(service):
        page = pages[service]
        items = [key for key in page if first.time <= key[0].time <= last.time]
        return _one(items, page, _MARKERS[service], filtered, unfiltered_only)

    co = inside("checkoutservice")
    if not co or co[1][0].session != first.session:
        return
    start, paid, confirmed = co[1]
    if not first.time < start.time < paid.time < confirmed.time < last.time:
        return
    row["checkout_call"] = co[0]
    row["session_candidate_ms"] = {"start_to_paid": _ms(start, paid), "paid_to_confirm": _ms(paid, confirmed)}
    shipping = inside("shippingservice")
    if not shipping:
        return
    quote, quoted, ship, shipped = shipping[1]
    if not start.time < quote.time < quoted.time < paid.time < ship.time < shipped.time < confirmed.time:
        return
    row["shipping_call"] = shipping[0]
    row["shipping_time_candidate_ms"] = {"quote": _ms(quote, quoted), "quote_done_to_ship": _ms(quoted, ship),
                                         "ship": _ms(ship, shipped)}
    row["cross_clock_candidate_ms"] = {"start_to_quote": _ms(start, quote)}
    payment = inside("paymentservice")
    if not payment:
        return
    charge, processed = payment[1]
    if quoted.time < charge.time <= processed.time < paid.time:
        row["payment_call"] = payment[0]
        row["payment_time_candidate_ms"] = {"charge": _ms(charge, processed)}
        row["cross_clock_candidate_ms"]["quote_done_to_charge"] = _ms(quoted, charge)


def _controls(groups, filtered):
    """Disjoint 30-second blocks. Compare only observations from the same three pages."""
    for calls, samples in groups.items():
        samples.sort(key=lambda pair: pair[0])
        while samples:
            start = samples[0][0]
            n = sum(t - start <= 30_000 * _MS for t, _ in samples)
            window, samples = samples[:n], samples[n:]
            result = {"calls": list(calls), "filtered_calls": sorted(filtered.intersection(calls)),
                      "span_ms": round((window[-1][0] - start) / _MS, 3)}
            # Same threshold as triage.log_preview.observations' slow_180ms_lines.
            for label, slow in (("below_180ms", False), ("at_least_180ms", True)):
                selected = [row for _, row in window if (row["http_ms"] >= 180) == slow]
                if not selected:
                    break
                values = [{"placing_to_placed": row["placing_to_placed_ms"], **row["session_candidate_ms"],
                           **row["shipping_time_candidate_ms"]} for row in selected]
                result[label] = {"n": len(values), "median_ms": {
                    key: round(median(v[key] for v in values), 3) for key in values[0]}}
            else:
                yield result


def analyze(record, *, unfiltered_only=False):
    """Use tool_call_id coordinates. Expose relative measurements and fixed labels only."""
    result = {"version": 1, "state": "abstain", "samples": [], "controls": [], "rpc_linked": False}
    try:
        events = observation_events(record)
        if not events:
            return result
        pages, filtered, discarded = _observations(record, events)
    except (KeyError, AttributeError, ValueError, TypeError, RecursionError):
        return result
    result["discarded_calls"] = discarded
    front = pages["frontend"]
    requests, groups = defaultdict(list), defaultdict(list)
    for key in front:
        requests[key[0].request].append(key)
    spans = {req: (min(x.time for x, _ in items), max(x.time for x, _ in items))
             for req, items in requests.items()}
    for req, items in requests.items():
        match = _one(items, front, _FRONT, filtered, unfiltered_only)
        if not match:
            continue
        call, (first, last, end) = match
        if (not first.time < last.time <= end.time or len({first.session, last.session, end.session}) != 1
                or end.elapsed < 0 or not within_request(first.time, end.time, end.elapsed)):
            continue
        row = {"frontend_call": call, "http_ms": end.elapsed, "placing_to_placed_ms": _ms(first, last)}
        overlap = any(other != req and lo <= last.time and hi >= first.time for other, (lo, hi) in spans.items())
        if overlap:
            row["unresolved"] = "frontend_overlap"
        else:
            _candidates(pages, filtered, first, last, row, unfiltered_only)
            for stage in ("checkout", "shipping", "payment"):
                if stage + "_call" not in row:
                    row["unresolved"] = stage + "_missing_or_ambiguous"
                    break
        row["filtered_calls"] = sorted(v for k, v in row.items() if k.endswith("_call") and v in filtered)
        result["samples"].append(row)
        if "shipping_call" in row:
            groups[call, row["checkout_call"], row["shipping_call"]].append((first.time, row))
    result["controls"] = list(_controls(groups, filtered))
    result["state"] = "observed" if result["samples"] else "no_complete_checkout"
    return result
