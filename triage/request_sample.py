"""Parse a frontend request completion in memory. Never export identities or timestamps."""

from __future__ import annotations

import re
from typing import NamedTuple

from triage.frontend_failures import _AMBIENT, _CHECKOUT, _ns
from triage.holmes_io import parse_object


class Completion(NamedTuple):
    session: str
    method: str
    path: str
    status: int
    ms: float
    end: int


def _duration(value):
    # Match the monitor's conversion, including decimals rendered as strings.
    if type(value) not in (int, float) and (
        not isinstance(value, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value)
    ):
        return None
    try:
        ms = float(value)
    except (ValueError, OverflowError):
        return None
    return ms if 0 <= ms < 2**63 else None


def completion(row):
    session = row.get("session")
    if (
        not isinstance(session, str)
        or not session
        or session != session.strip()
        or session.lower() in _AMBIENT
        or session.lower().startswith("b05e0001-")
        or any(row.get(k, "server") != "server" for k in ("container", "container_name"))
    ):
        return None
    method, path = row.get("http.req.method"), row.get("http.req.path")
    code = str(row.get("http.resp.status"))
    ms, end = _duration(row.get("http.resp.took_ms")), _ns(row.get("timestamp"))
    if (
        not isinstance(path, str)
        or not path.startswith("/")
        or not isinstance(method, str)
        or not re.fullmatch("[A-Z]+", method)
        or not re.fullmatch("[2-5][0-9][0-9]", code)
        or ms is None
        or end is None
    ):
        return None
    return Completion(session, method, path, int(code), ms, end)


def completions(body):
    """Retain unreadable completions with known IDs as possible contradictions."""
    for line in body.splitlines():
        try:
            row = parse_object(line)
        except (ValueError, RecursionError):
            continue
        if row.get("message") != "request complete":
            continue
        req = row.get("http.req.id")
        if isinstance(req, str) and req and req.strip() == req:
            yield req, completion(row)


def category(item):
    if item is None:
        return None
    order = item.path == _CHECKOUT[1]
    # The historical and current summaries differ on 3xx/4xx checkouts.
    if order and (item.method != _CHECKOUT[0] or item.status // 100 not in (2, 5)):
        return None
    return ("order" if order else "other") + ("_5xx" if item.status >= 500 else "_ok")
