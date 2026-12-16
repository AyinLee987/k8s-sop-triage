"""Give a reviewer every visible line position on three verified pages without its free text."""

from __future__ import annotations

import re

from triage import currency_draft, log_pages, trajectory
from triage import currency_timing as ct

_FRONTEND = {
    "request started": "start",
    "request complete": "end",
    "placing order": "placing",
    "order placed": "placed",
    "home": "home",
    "ENV_PLATFORM is: local": "platform",
}
_ROUTE = {("GET", "/"): "home", ("POST", "/cart/checkout"): "order"}
_PLACE = re.compile(r'^\[PlaceOrder\] user_id="([^"]+)" ')


def _alias(mapping, value, prefix):
    if type(value) is not str or not value.strip() or value != value.strip():
        raise ValueError("missing identity")
    return mapping.setdefault(value, prefix + str(len(mapping) + 1))


def _source(raw, trace, note):
    params = {}
    events = log_pages.reviewed_events(raw, trace, params)
    wanted = {note[name]["call"]: name for name in ("frontend", "checkout", "currency")}
    pages = {}
    for e, body, footer, counts in log_pages.validated_pages(raw, events, params, [ct._FE, ct._FX, ct._CO]):
        n = e["call"]
        if n not in wanted:
            continue
        rows = ct._read(body, params[n], footer, e["service"])
        length = len(body.splitlines())
        if not rows or length != counts[1] or length > 1000:
            raise ValueError("incomplete page")
        pages[wanted.pop(n)] = (length, counts[3], {r.number: r for r in rows})
    if wanted:
        raise ValueError("missing source page")
    return pages


def _checkout(row, sessions):
    match = _PLACE.match(row.msg)
    if match:
        return ["place", _alias(sessions, match[1], "S")]
    if row.msg.startswith("payment went through ("):
        return ["paid", None]
    if row.msg.startswith("order confirmation email sent to "):
        return ["confirmed", None]
    return ["other", None]


def _frontend(row, requests, sessions):
    d = row.data
    return [
        _FRONTEND.get(row.msg, "other"),
        _ROUTE.get((d.get("http.req.method"), d.get("http.req.path")), "other"),
        _alias(requests, d.get("http.req.id"), "R"),
        _alias(sessions, d.get("session"), "S"),
    ]


def project(raw):
    if currency_draft.plan(raw) is None:
        return None
    trace = trajectory.review(raw)
    note = ct.inspect(raw, trace)
    _, _, _, home, wait, _ = ct._claim(raw)
    sources = _source(raw, trace, note)
    origin = min(r.time for _, _, rows in sources.values() for r in rows.values())
    requests, sessions = {}, {}
    pages = {}
    for name, short in (("frontend", "F"), ("checkout", "C"), ("currency", "M")):
        length, omitted, rows = sources[name]
        entries = []
        for number in range(1, length + 1):
            row = rows.get(number)
            if row is None:
                # _read only skips a fixed, unclocked frontend platform message.
                if name != "frontend":
                    raise ValueError("unparsed line")
                entries.append([f"{short}{number}", None, "unclocked", None, None, None])
                continue
            if name == "frontend":
                tail = _frontend(row, requests, sessions)
            elif name == "checkout":
                tail = _checkout(row, sessions)
            else:
                tail = ["list" if row.msg == ct._LIST else "converted"]
            entries.append([f"{short}{number}", ct._ms(row.time - origin), *tail])
        pages[short] = {"omitted": omitted, "entries": entries}

    def clock(value):
        return ct._ms(ct._near(origin, value) - origin)

    matches = [alias for rid, alias in requests.items() if rid.startswith(home[0])]
    if len(matches) != 1:
        raise ValueError("ambiguous request")
    return {
        "columns": {
            "F": ["ref", "printed_ms", "event", "route", "request", "session"],
            "C": ["ref", "printed_ms", "event", "session_if_logged"],
            "M": ["ref", "printed_ms", "event"],
        },
        "pages": pages,
        "claims": {
            "home": {
                "request": matches[0],
                "starts": clock(home[1]),
                "list_at": clock(home[2]),
                "after_ms": int(home[3]),
                "ends": clock(home[4]),
            },
            "gap": {
                "conversions": [clock(wait[0]), clock(wait[1])],
                "gap_ms": int(wait[2]),
                "place": clock(wait[3]),
                "paid": clock(wait[4]),
            },
        },
        "scope": {"clock_offsets_known": False, "shared_rpc_id": False, "unit": "ms"},
    }
