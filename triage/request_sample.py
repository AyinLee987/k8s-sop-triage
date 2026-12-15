"""Parse a frontend request completion in memory. Never export identities or timestamps."""

from __future__ import annotations

import json
import re
from typing import NamedTuple

from triage import traffic_scope
from triage.frontend_failures import _AMBIENT, _CHECKOUT, _ns
from triage.holmes_io import _invalid_number, parse_object


class Completion(NamedTuple):
    session: str
    method: str
    path: str
    status: int
    ms: float
    end: int

    @property
    def took_ms(self):
        return self.ms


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


def completion(row, *, scope=traffic_scope.CURRENT):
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
    if scope is not None and (scope != traffic_scope.CURRENT or traffic_scope.is_health(path, session)):
        return None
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


def _identifier(value):
    return isinstance(value, str) and bool(value) and value.strip() == value


def _ambiguous_ids(line):
    """Recover top-level IDs only, never a fact from a duplicate-key object."""
    try:
        # Tuples distinguish JSON objects from arrays and retain every key.
        fields = json.loads(line, object_pairs_hook=tuple, parse_constant=_invalid_number)
    except (ValueError, RecursionError):
        return ()
    if not isinstance(fields, tuple) or ("message", "request complete") not in fields:
        return ()
    return dict.fromkeys(value for key, value in fields if key == "http.req.id" and _identifier(value))


def completions(body, *, pod=None, scope=traffic_scope.CURRENT):
    """Retain unreadable completions with known IDs as possible contradictions."""
    prefix = (
        f"{pod}/server: " if isinstance(pod, str) and re.fullmatch(r"frontend(?:-[a-z0-9]+)*", pod) else ""
    )
    for line in body.splitlines():
        line = line.removeprefix(prefix)
        if not line.lstrip().startswith("{"):
            continue
        try:
            row = parse_object(line)
        except (json.JSONDecodeError, RecursionError):
            continue
        except ValueError:
            for req in _ambiguous_ids(line):
                yield req, None
            continue
        if row.get("message") != "request complete":
            continue
        req = row.get("http.req.id")
        if _identifier(req):
            yield req, completion(row, scope=scope)


def page_completions(record, event, body):
    """Recover the exact pod for a frontend page already checked by visible_log_pages."""
    from triage.trajectory import _arguments, _dict, _id, _list

    calls = _list(record.get("tool_calls"))
    number = event.get("call")
    if (
        event.get("service") != "frontend"
        or not event.get("boutique")
        or event.get("tool") != "fetch_pod_logs"
        or event.get("status") != "success"
        or type(number) is not int
        or not 1 <= number <= len(calls)
    ):
        return
    cid = _id(_dict(calls[number - 1]).get("tool_call_id"))
    messages = _list(record.get("messages") or record.get("conversation_history"))
    requests = [
        req
        for msg in messages
        if _dict(msg).get("role") == "assistant"
        for req in _list(msg.get("tool_calls"))
        if _dict(req).get("id") == cid
    ]
    if not cid or len(requests) != 1 or not (params := _arguments(requests[0])):
        return
    yield from completions(body, pod=params.get("pod_name"), scope=traffic_scope.recorded_scope(record))


def category(item):
    if item is None:
        return None
    order = item.path == _CHECKOUT[1]
    # The historical and current summaries differ on 3xx/4xx checkouts.
    if order and (item.method != _CHECKOUT[0] or item.status // 100 not in (2, 5)):
        return None
    return ("order" if order else "other") + ("_5xx" if item.status >= 500 else "_ok")
