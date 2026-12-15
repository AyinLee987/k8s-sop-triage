"""Local evidence in visible frontend log pages. No attribution or extrapolation to unseen traffic."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone

from triage.log_preview import FOOTER, split_output
from triage.traffic_scope import is_health

# Keep this offline reader independent of remediate's lifecycle and cluster dependencies.
_AMBIENT = {"00000000-0000-4000-8000-00000000a001", "00000000-0000-4000-8000-00000000a002"}
_CHECKOUT = ("POST", "/cart/checkout")
_ROUTES = {("GET", "/"), ("GET", "/cart"), ("POST", "/cart"), _CHECKOUT}
_CLOCK = re.compile(
    r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-5][0-9]:[0-5][0-9])"
    r"(?:\.([0-9]{1,9}))?(Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MS = 1_000_000


def _ns(value):
    """Preserve RFC3339Nano precision across second boundaries and offsets."""
    match = _CLOCK.fullmatch(value) if isinstance(value, str) else None
    if not match:
        return None
    try:
        stamp = datetime.fromisoformat(match[1] + match[3].replace("Z", "+00:00"))
    except ValueError:
        return None
    delta = stamp - _EPOCH
    seconds = delta.days * 86400 + delta.seconds
    return seconds * 10**9 + int((match[2] or "").ljust(9, "0"))


def _pages(record, events):
    for event, body, _ in visible_log_pages(record, events, ("frontend",)):
        yield event, body


def visible_log_pages(record, events, services):
    """Only current application containers in the requested Boutique service set."""
    # normalize has already matched each response to one request by ID. A response
    # is visible only if at least one assistant turn followed it.
    from triage.trajectory import _arguments, _dict, _id, _list, _log_body

    calls = _list(record.get("tool_calls"))
    requests, responses = {}, {}
    turns = 0
    for message in _list(record.get("messages") or record.get("conversation_history")):
        msg = _dict(message)
        if msg.get("role") == "assistant":
            turns += 1
            for request in _list(msg.get("tool_calls")):
                req = _dict(request)
                requests[_id(req.get("id"))] = req
        if msg.get("role") == "tool":
            responses[_id(msg.get("tool_call_id"))] = msg.get("content")
    for event in events:
        if (
            event.get("tool") != "fetch_pod_logs" or event.get("status") != "success"
            or event.get("service") not in services or not event.get("boutique")
            or not event.get("target") or not event.get("visible_from") or event["visible_from"] > turns
        ):
            continue
        cid = calls[event["call"] - 1]["tool_call_id"]
        args = _arguments(requests[cid])
        if (
            not args or not re.fullmatch(re.escape(event["service"]) + r"(?:-[a-z0-9]+)*", args["pod_name"])
            or any(args.get(k) not in (None, "", "server") for k in ("container_name", "container"))
            or any(args.get(k) for k in ("previous", "previous_logs", "all_containers"))
        ):
            continue
        body, footer = split_output(_log_body(responses[cid]))
        if footer:
            # An explicitly different or ambiguous tool target overrides the request echo.
            lines = footer.splitlines()
            if any(
                [line for line in lines if line.startswith(f"- {key}:")] != [f"- {key}: {args[field]}"]
                for key, field in (("Pod", "pod_name"), ("Namespace", "namespace"))
            ):
                continue
        if not FOOTER.search(body):  # ambiguous/truncated metadata must not become evidence
            yield event, body, footer


# Bind all three facts in the payment error itself. "400 ms" and a quoted policy
# elsewhere on the line do not establish the reason for the failed request.
_CARD = re.compile(
    r"(?:^|:\s+)rpc\s+(?:error:\s*code\s*=\s*)?Code\(400\)\s+(?:desc\s*=\s*)?(?:Sorry,\s*we\s+)?"
    r"cannot process visa_electron credit cards\.\s*Only VISA (?:or|and) MasterCard is accepted\.?\s*$",
    re.IGNORECASE | re.ASCII,
)


def _card_error(row, done, completed):
    reason = row.get("error")
    failed = _ns(row.get("timestamp"))
    if failed is None or failed > completed or not isinstance(reason, str) or not _CARD.search(reason):
        return False
    # The logged duration is rounded down to milliseconds. A matching ID does not
    # rescue an error that predates the request itself.
    if "http.resp.took_ms" in done:
        elapsed = done["http.resp.took_ms"]
        if (
            type(elapsed) not in (int, float)
            or not 0 <= elapsed < 2**63
            or completed - failed >= (elapsed + 1) * _MS
        ):
            return False
    return True


_UNCERTAIN = re.compile(
    r"可能|不确定|假设|如果|并非|不是|未必|据称|疑似|备选|待核|无法|没有|否认|不排除|不一定|解释不了|"
    r"(?:不|未)(?:能|会|足以|应)?(?:解释|说明|导致|拒收|确认|发生|存在)|[？?“”\"‘’]"
)


def burst_phrase(observation):
    count, path = observation["count"], re.escape(observation["path"])
    return rf"(?<![0-9.]){count}\s*个\s*{path}\s+(?:HTTP\s*)?500"


def mentions_failure(kind, text, observation):
    """Require an affirmative symptom phrase, never a latency unit or a path prefix."""
    if not isinstance(text, str) or _UNCERTAIN.search(text) or observation["kind"] != kind:
        return False
    if kind == "card_rejection":
        return bool(re.search(r"拒收\s*visa_electron\b", text, re.IGNORECASE | re.ASCII))
    if kind != "http_500_burst":
        return False
    boundary = r"(?!\s*[(（]?\s*(?:[mM][sS]|毫秒|秒))(?=\s*(?:$|[，,；;。（(）)]))"
    return bool(re.search(burst_phrase(observation) + boundary, text))


def _observations(record, events):
    """Conflicting identities or completions disqualify that ID. Never join facts across pages."""
    from triage.trajectory import _id, _unique_fields

    identities, signatures, conflicts = {}, {}, set()
    pages = []
    for event, body in _pages(record, events):
        page = defaultdict(dict)
        for line in body.splitlines():
            try:
                row = json.loads(line, object_pairs_hook=_unique_fields)
            except (ValueError, RecursionError):
                continue
            if not isinstance(row, dict) or row.get("message") not in ("request complete", "request error"):
                continue
            req = _id(row.get("http.req.id"))
            if not req or req.strip() != req:
                continue
            session = _id(row.get("session"))
            route = (_id(row.get("http.req.method")), _id(row.get("http.req.path")))
            if (
                not session or session.strip() != session or session.lower() in _AMBIENT
                or session.lower().startswith("b05e0001-") or is_health(route[1], session) or route not in _ROUTES
                or any(row.get(k, "server") != "server" for k in ("container", "container_name"))
            ):
                conflicts.add(req)
                continue
            identity = (event["target"], session, route)
            key = req, row["message"]
            signature = (
                row.get("timestamp"), str(row.get("http.resp.status")), row.get("http.resp.took_ms"), row.get("error"),
            )
            if identities.setdefault(req, identity) != identity or signatures.setdefault(key, signature) != signature:
                conflicts.add(req)
                continue
            page[req][row["message"]] = row
        pages.append((event, page))
    for event, page in sorted(pages, key=lambda pair: (pair[0]["visible_from"], pair[0]["call"])):
        failed = {}
        for req, rows in page.items():
            done = rows.get("request complete", {})
            if req in conflicts or str(done.get("http.resp.status")) != "500":
                continue
            stamp = _ns(done.get("timestamp"))
            if stamp is None:
                continue
            route = identities[req][2]
            card = route == _CHECKOUT and _card_error(rows.get("request error", {}), done, stamp)
            failed[req] = (route, stamp, card)
        yield event, failed


@dataclass(frozen=True, repr=False)
class _FailureGroup:
    """Only fact is public. Keep original IDs and completion times local to timing checks."""

    fact: dict
    target: int
    method: str
    members: dict[str, int]
    page_ids: frozenset[str]


def _failure_groups(record, events):
    """Select each disjoint cluster once, before projecting away its membership."""
    rejected, clustered = set(), set()
    for event, failed in _observations(record, events):
        ref = {"call": event["call"], "visible_from": event["visible_from"]}
        page_ids = frozenset(failed)
        groups = defaultdict(list)
        for req, (route, stamp, card) in failed.items():
            if card and req not in rejected:
                fact = {**ref, "kind": "card_rejection", "path": _CHECKOUT[1], "count": 1, "span_ms": 0}
                rejected.add(req)
                yield _FailureGroup(fact, event["target"], route[0], {req: stamp}, page_ids)
            if req not in clustered:
                groups[route].append((stamp, req))
        for (method, path), times in groups.items():
            times.sort()
            start = end = 0
            while start < len(times):
                while end < len(times) and times[end][0] - times[start][0] <= 2 * _MS:
                    end += 1
                if end - start < 3:
                    start += 1
                    continue
                span = times[end - 1][0] - times[start][0]
                fact = {
                    **ref,
                    "kind": "http_500_burst",
                    "path": path,
                    "count": end - start,
                    "span_ms": (span + _MS - 1) // _MS,
                }
                members = {req: stamp for stamp, req in times[start:end]}
                clustered.update(members)
                yield _FailureGroup(fact, event["target"], method, members, page_ids)
                start = end


def evidence(record, events) -> list[dict]:
    """Earliest supporting page per rejection or disjoint cluster. Spans use completions only.

    A single refusal therefore has span_ms=0 regardless of how long the request took.
    """
    return [group.fact for group in _failure_groups(record, events)]
